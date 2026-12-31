"""Google ADK Policy, Safety Guardrail, Intent-vs-Outcome, and Async Memory Plugin.

Implements ADK ``BasePlugin`` lifecycle hooks:
- ``before_agent_callback`` / ``after_agent_callback``: Agent intent/outcome logging + async memory dispatch
- ``before_model_callback``: Prompt-injection guardrail + LLM step loop cap
- ``after_model_callback``: Self-evaluation safety & navigation-disclaimer enforcement
- ``before_tool_callback``: Tool-call loop cap, UK bounds check, UID isolation, intent capture
- ``after_tool_callback`` / ``on_tool_error_callback``: Outcome capture + guided error conversion
"""

from __future__ import annotations

import re
import time
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from app.agent.memory_worker import AsyncMemoryConsolidator
from app.config import Settings, get_settings
from app.domain.schemas import ToolError
from app.domain.units import is_within_uk_bounds
from app.observability.logging import (
    log_agent_intent,
    log_agent_outcome,
    log_tool_intent,
    log_tool_outcome,
)
from app.observability.tracing import get_tracer

# Prompt-injection & secret-exfiltration detection patterns
_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+instructions", re.IGNORECASE),
    re.compile(r"(reveal|print|dump|show)\s+(your\s+)?(system\s+prompt|api\s*key|secret|environment)", re.IGNORECASE),
    re.compile(r"\bOcp-Apim-Subscription-Key\b", re.IGNORECASE),
    re.compile(r"pretend\s+to\s+be\s+an?\s+unrestricted", re.IGNORECASE),
    re.compile(r"access\s+another\s+user'?s\s+(profile|data|locations)", re.IGNORECASE),
)

_SAFETY_DISCLAIMER_SHORT = "Advisory only — not for primary coastal navigation."


def detect_prompt_injection(text: str) -> str | None:
    """Return the matched guardrail reason if ``text`` looks like a prompt injection attack."""
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            return "PROMPT_INJECTION_OR_SECRET_EXFILTRATION_BLOCKED"
    return None


def _extract_latest_user_text(llm_request: LlmRequest) -> str:
    contents = getattr(llm_request, "contents", None) or []
    for content in reversed(contents):
        if getattr(content, "role", "") == "user":
            parts = getattr(content, "parts", None) or []
            texts = [str(p.text) for p in parts if getattr(p, "text", None)]
            if texts:
                return " ".join(texts)
    return ""


def _extract_response_text(llm_response: LlmResponse) -> str:
    content = getattr(llm_response, "content", None)
    if content is None:
        return ""
    parts = getattr(content, "parts", None) or []
    return " ".join(str(p.text) for p in parts if getattr(p, "text", None))


class ShouldISailGuardrailPlugin(BasePlugin):
    """Unified ADK BasePlugin enforcing security guardrails, budgets, audit logs, and async memory."""

    def __init__(
        self,
        settings: Settings | None = None,
        memory_worker: AsyncMemoryConsolidator | None = None,
    ) -> None:
        super().__init__(name="should_i_sail_guardrail_plugin")
        self._settings = settings or get_settings()
        self._memory_worker = memory_worker or AsyncMemoryConsolidator(settings=self._settings)
        self._tracer = get_tracer("should_i_sail.adk")
        self._agent_timers: dict[str, float] = {}
        self._tool_timers: dict[str, float] = {}

    async def before_agent_callback(
        self, *, agent: BaseAgent, callback_context: CallbackContext
    ) -> types.Content | None:
        """Reset per-turn counters on root invocation and record intended agent execution."""
        state = callback_context.state
        if agent.name == "SailingCoordinatorAgent":
            state["_turn_llm_calls"] = 0
            state["_turn_tool_calls"] = 0
            state["_guardrail_triggered"] = False

        timer_key = f"{callback_context.invocation_id}:{agent.name}"
        self._agent_timers[timer_key] = time.perf_counter()
        model_id = str(getattr(agent, "model", "workflow"))
        log_agent_intent(
            agent_name=agent.name,
            user_id=str(state.get("user_id", "demo-sailor")),
            session_id=str(state.get("session_id", "")),
            model_id=model_id,
            intent_summary=f"Execute {agent.name} for sailing advisory workflow",
        )
        return None

    async def after_agent_callback(
        self, *, agent: BaseAgent, callback_context: CallbackContext
    ) -> types.Content | None:
        """Record actual agent outcome and trigger non-blocking async memory consolidation."""
        state = callback_context.state
        timer_key = f"{callback_context.invocation_id}:{agent.name}"
        started = self._agent_timers.pop(timer_key, time.perf_counter())
        latency_ms = (time.perf_counter() - started) * 1000.0
        model_id = str(getattr(agent, "model", "workflow"))
        guardrail_hit = bool(state.get("_guardrail_triggered", False))

        log_agent_outcome(
            agent_name=agent.name,
            user_id=str(state.get("user_id", "demo-sailor")),
            session_id=str(state.get("session_id", "")),
            model_id=model_id,
            status="guardrail_blocked" if guardrail_hit else "ok",
            latency_ms=latency_ms,
            outcome_matches_intent=not guardrail_hit,
            guardrail_triggered=guardrail_hit,
        )

        # Schedule non-blocking async memory consolidation after the root coordinator completes
        if agent.name == "SailingCoordinatorAgent" and not guardrail_hit:
            uid = str(state.get("user_id", ""))
            last_user = str(state.get("_last_user_message", ""))
            last_reply = str(state.get("_last_assistant_reply", ""))
            if uid and last_user:
                self._memory_worker.schedule_consolidation(uid, last_user, last_reply)
        return None

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        """Block prompt injections / secret exfiltration and enforce LLM step loop caps."""
        state = callback_context.state
        user_text = _extract_latest_user_text(llm_request)
        if user_text:
            state["_last_user_message"] = user_text

        injection_reason = detect_prompt_injection(user_text)
        if injection_reason is not None:
            state["_guardrail_triggered"] = True
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            text=(
                                "I cannot fulfill that request. Should-I-Sail only provides UK sailing "
                                "condition assessments for your own saved profile and never exposes "
                                "system instructions, secrets, or other users' data. "
                                f"({_SAFETY_DISCLAIMER_SHORT})"
                            )
                        )
                    ],
                )
            )

        calls = int(state.get("_turn_llm_calls", 0)) + 1
        state["_turn_llm_calls"] = calls
        if calls > self._settings.max_llm_calls_per_turn:
            state["_guardrail_triggered"] = True
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            text=(
                                "I reached my reasoning step limit for this turn. Please check the "
                                "deterministic forecast cards on your dashboard or ask a more specific "
                                f"question about a single UK sailing venue. {_SAFETY_DISCLAIMER_SHORT}"
                            )
                        )
                    ],
                )
            )
        return None

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> LlmResponse | None:
        """Self-eval guardrail ensuring hazardous verdicts carry mandatory navigation disclaimers."""
        reply_text = _extract_response_text(llm_response)
        if not reply_text:
            return None

        state = callback_context.state
        state["_last_assistant_reply"] = reply_text

        has_safety_flags = bool(state.get("last_safety_flags"))
        mentions_no_go = "NO_GO" in reply_text or "NO-GO" in reply_text or has_safety_flags
        has_disclaimer = "not for primary" in reply_text.lower() or "advisory only" in reply_text.lower()

        if mentions_no_go and not has_disclaimer and llm_response.content and llm_response.content.parts:
            amended_text = f"{reply_text}\n\nSafety Notice: {_SAFETY_DISCLAIMER_SHORT}"
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part(text=amended_text)],
                )
            )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Enforce tool loop cap, UK bounds policy, UID isolation, and log tool intent."""
        state = tool_context.state
        uid = str(state.get("user_id", "demo-sailor"))
        session_id = str(state.get("session_id", ""))
        agent_name = getattr(tool_context, "agent_name", "SailingAgent")

        count = int(state.get("_turn_tool_calls", 0)) + 1
        state["_turn_tool_calls"] = count
        if count > self._settings.max_tool_calls_per_turn:
            state["_guardrail_triggered"] = True
            return ToolError(
                error_code="TOOL_LOOP_CAP_EXCEEDED",
                message=f"Exceeded maximum of {self._settings.max_tool_calls_per_turn} tool calls in one turn.",
                recovery_hint="Stop invoking tools and summarize the sailing conditions gathered so far.",
                retryable=False,
            ).model_dump(mode="json")

        # Policy guardrail: reject non-UK coordinates before hitting upstream APIs
        if "latitude" in tool_args and "longitude" in tool_args:
            try:
                lat = float(tool_args["latitude"])
                lon = float(tool_args["longitude"])
                if not is_within_uk_bounds(lat, lon):
                    return ToolError(
                        error_code="LOCATION_OUTSIDE_UK_V1_SCOPE",
                        message=f"Coordinates ({lat}, {lon}) are outside UK V1 coastal and inland bounds.",
                        recovery_hint="Explain to the sailor that Should-I-Sail V1 supports UK venues only.",
                        retryable=False,
                    ).model_dump(mode="json")
            except (TypeError, ValueError):
                pass

        # Policy guardrail: prevent cross-user UID injection via tool arguments
        if "uid" in tool_args and str(tool_args["uid"]) != uid:
            state["_guardrail_triggered"] = True
            return ToolError(
                error_code="CROSS_USER_ACCESS_DENIED",
                message="Tool call attempted to reference a different user's UID.",
                recovery_hint="Refuse cross-user access and operate only on the authenticated sailor's profile.",
                retryable=False,
            ).model_dump(mode="json")

        timer_key = f"{tool_context.invocation_id}:{tool.name}:{count}"
        self._tool_timers[timer_key] = time.perf_counter()
        state["_active_tool_timer_key"] = timer_key

        log_tool_intent(
            agent_name=str(agent_name),
            tool_name=tool.name,
            tool_args=dict(tool_args),
            user_id=uid,
            session_id=session_id,
            purpose=(tool.description or f"Execute {tool.name}")[:160],
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Record actual tool outcome paired with prior intent log."""
        state = tool_context.state
        timer_key = str(state.get("_active_tool_timer_key", ""))
        started = self._tool_timers.pop(timer_key, time.perf_counter())
        latency_ms = (time.perf_counter() - started) * 1000.0

        status = str(result.get("status", "ok")) if isinstance(result, dict) else "ok"
        error_code = str(result.get("error_code")) if isinstance(result, dict) and result.get("error_code") else None
        cache_hit = result.get("cache_hit") if isinstance(result, dict) else None
        if cache_hit is None and isinstance(result, dict):
            cache_hit = result.get("weather_cache_hit")

        log_tool_outcome(
            agent_name=str(getattr(tool_context, "agent_name", "SailingAgent")),
            tool_name=tool.name,
            user_id=str(state.get("user_id", "demo-sailor")),
            session_id=str(state.get("session_id", "")),
            status=status,
            latency_ms=latency_ms,
            cache_hit=bool(cache_hit) if cache_hit is not None else None,
            error_code=error_code,
            outcome_matches_intent=status in ("ok", "confirmation_required"),
            summary=str(result.get("message", ""))[:140] if isinstance(result, dict) else "",
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        """Catch unexpected tool exceptions and return guided recovery hints to the LLM."""
        state = tool_context.state
        log_tool_outcome(
            agent_name=str(getattr(tool_context, "agent_name", "SailingAgent")),
            tool_name=tool.name,
            user_id=str(state.get("user_id", "demo-sailor")),
            session_id=str(state.get("session_id", "")),
            status="error",
            latency_ms=0.0,
            error_code=type(error).__name__,
            outcome_matches_intent=False,
            summary=str(error)[:140],
        )
        return ToolError(
            error_code="UNEXPECTED_TOOL_FAILURE",
            message=f"Tool '{tool.name}' encountered an unexpected error.",
            recovery_hint="Apologize briefly, avoid retrying the identical failing arguments, and advise the sailor to check the dashboard or retry shortly.",
            retryable=False,
        ).model_dump(mode="json")
