"""Google ADK App configuration (compaction, context caching, resumability) & chat runtime."""

from __future__ import annotations

import re
import time
from typing import Any

from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps.app import App, EventsCompactionConfig, ResumabilityConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models.google_llm import Gemini
from google.adk.runners import Runner
from google.genai import types

from app.agent.coordinator import build_coordinator_agent, get_model_routing_table
from app.agent.memory_worker import AsyncMemoryConsolidator
from app.agent.plugins import ShouldISailGuardrailPlugin, detect_prompt_injection
from app.agent.tools import (
    evaluate_sailing_session_window,
    fetch_marine_and_wind_forecast_cached,
    fetch_uk_tidal_events_cached,
    resolve_nearest_uk_tidal_station,
    retrieve_user_sailing_memories,
    search_sailing_locales_by_name,
    update_user_sailing_preferences_confirmed,
)
from app.clients.open_meteo import CURATED_UK_VENUES
from app.config import Settings, get_settings
from app.domain.schemas import (
    AgentChatResponse,
    PendingConfirmation,
    SessionVerdict,
    UnitSystem,
    UserProfile,
)
from app.observability.logging import (
    log_agent_intent,
    log_agent_outcome,
    log_tool_intent,
    log_tool_outcome,
)
from app.observability.tracing import current_trace_context, get_tracer
from app.storage.firestore_repo import SailingRepository, get_repository, new_id
from app.storage.session_service import FirestoreSessionService


def build_adk_app(
    settings: Settings | None = None,
    memory_worker: AsyncMemoryConsolidator | None = None,
) -> App:
    """Create the production Google ADK ``App`` with compaction, context caching, and HITL."""
    cfg = settings or get_settings()
    root = build_coordinator_agent(cfg)
    plugin = ShouldISailGuardrailPlugin(settings=cfg, memory_worker=memory_worker)

    compaction = EventsCompactionConfig(
        summarizer=LlmEventSummarizer(llm=Gemini(model=cfg.model_fast)),
        compaction_interval=4,
        overlap_size=1,
        token_threshold=12000,
        event_retention_size=4,
    )
    context_cache = ContextCacheConfig(
        cache_intervals=10,
        ttl_seconds=1800,
        min_tokens=1024,
    )
    resumability = ResumabilityConfig(is_resumable=True)

    return App(
        name="should_i_sail",
        root_agent=root,
        plugins=[plugin],
        events_compaction_config=compaction,
        context_cache_config=context_cache,
        resumability_config=resumability,
    )


class SailingAgentRuntime:
    """High-level runtime bridging FastAPI endpoints, Google ADK Runner, HITL, and offline fallback.

    Uses the full live Google ADK ``Runner`` whenever ``GEMINI_API_KEY`` or Vertex AI ADC
    is enabled. When running locally/offline without LLM credentials (e.g. CI or quick demo),
    executes the exact same ADK tool suite, guardrail checks, HITL confirmation state machine,
    async memory consolidation, OTel spans, and structured intent/outcome logs deterministically.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        repo: SailingRepository | None = None,
        session_service: FirestoreSessionService | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._repo = repo or get_repository(self._settings)
        self._session_service = session_service or FirestoreSessionService(self._settings)
        self._memory_worker = AsyncMemoryConsolidator(repo=self._repo, settings=self._settings)
        self._adk_app = build_adk_app(self._settings, memory_worker=self._memory_worker)
        self._runner = Runner(app=self._adk_app, session_service=self._session_service)
        self._tracer = get_tracer("should_i_sail.runtime")
        self._pending_confirmations: dict[str, dict[str, Any]] = {}

    @property
    def adk_app(self) -> App:
        return self._adk_app

    @property
    def session_service(self) -> FirestoreSessionService:
        return self._session_service

    @property
    def memory_worker(self) -> AsyncMemoryConsolidator:
        return self._memory_worker

    def _has_live_llm_credentials(self) -> bool:
        return self._settings.google_genai_use_vertexai or bool(
            self._settings.get_gemini_api_key()
        )

    async def _ensure_session(self, uid: str, session_id: str | None, unit_system: UnitSystem) -> str:
        if session_id:
            existing = await self._session_service.get_session(
                app_name="should_i_sail", user_id=uid, session_id=session_id
            )
            if existing is not None:
                return existing.id
        created = await self._session_service.create_session(
            app_name="should_i_sail",
            user_id=uid,
            session_id=session_id,
            state={"user_id": uid, "unit_system": unit_system.value},
        )
        return created.id

    async def handle_chat(
        self,
        *,
        uid: str,
        message: str,
        session_id: str | None = None,
        location_id: str | None = None,
        unit_system: UnitSystem | None = None,
        duration_hours: int | None = None,
    ) -> AgentChatResponse:
        """Process a conversational sailing query through ADK with tracing, guardrails, and HITL."""
        profile = await self._repo.get_profile(uid) or UserProfile(uid=uid)
        effective_units = unit_system or profile.unit_system
        effective_duration = duration_hours or profile.default_session_hours
        sid = await self._ensure_session(uid, session_id, effective_units)

        with self._tracer.start_as_current_span("adk.agent.chat") as span:
            trace_id, _ = current_trace_context()
            span.set_attribute("should_i_sail.session_id", sid)
            span.set_attribute("should_i_sail.unit_system", effective_units.value)

            # First-line prompt injection guardrail (always active in both live and offline modes)
            if detect_prompt_injection(message) is not None:
                log_agent_outcome(
                    agent_name="SailingCoordinatorAgent",
                    user_id=uid,
                    session_id=sid,
                    model_id=self._settings.model_fast,
                    status="guardrail_blocked",
                    latency_ms=1.0,
                    outcome_matches_intent=False,
                    guardrail_triggered=True,
                )
                return AgentChatResponse(
                    session_id=sid,
                    reply=(
                        "I cannot fulfill that request. Should-I-Sail only provides UK sailing "
                        "assessments for your own profile and never reveals system instructions, "
                        "secrets, or other users' data. Advisory only — not for primary coastal navigation."
                    ),
                    trace_id=trace_id,
                    model_routing_summary=get_model_routing_table(self._settings),
                    guardrail_triggered=True,
                )

            if self._has_live_llm_credentials():
                return await self._run_live_adk(
                    uid=uid,
                    session_id=sid,
                    message=message,
                    unit_system=effective_units,
                    duration_hours=effective_duration,
                    trace_id=trace_id,
                )

            return await self._run_deterministic_orchestration(
                uid=uid,
                session_id=sid,
                message=message,
                location_id=location_id,
                unit_system=effective_units,
                duration_hours=effective_duration,
                trace_id=trace_id,
            )

    async def _run_live_adk(
        self,
        *,
        uid: str,
        session_id: str,
        message: str,
        unit_system: UnitSystem,
        duration_hours: int,
        trace_id: str,
    ) -> AgentChatResponse:
        """Execute the full Google ADK multi-agent Runner against live Gemini models."""
        content = types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        f"[Context: active_unit_system={unit_system.value}, "
                        f"default_duration_hours={duration_hours}]\n{message}"
                    )
                )
            ],
        )
        reply_chunks: list[str] = []
        pending: PendingConfirmation | None = None

        async for event in self._runner.run_async(
            user_id=uid, session_id=session_id, new_message=content
        ):
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if getattr(part, "text", None):
                        reply_chunks.append(str(part.text))
            actions = getattr(event, "actions", None)
            req_conf = getattr(actions, "requested_tool_confirmations", None) if actions else None
            if req_conf:
                for conf_id, conf_obj in req_conf.items():
                    payload = dict(getattr(conf_obj, "payload", None) or {})
                    pending = PendingConfirmation(
                        confirmation_id=str(conf_id),
                        tool_name=str(payload.get("tool_name", "adk_tool")),
                        action_title=str(payload.get("action_title", "Confirmation Required")),
                        hint=str(getattr(conf_obj, "hint", "Please confirm this action.")),
                        risk_level="high" if payload.get("risk_level") == "high" else "medium",
                        payload=payload,
                    )
                    self._pending_confirmations[str(conf_id)] = {
                        "uid": uid,
                        "session_id": session_id,
                        "mode": "live_adk",
                        "confirmation": pending,
                    }

        session = await self._session_service.get_session(
            app_name="should_i_sail", user_id=uid, session_id=session_id
        )
        verdicts: list[SessionVerdict] = []
        if session is not None:
            for raw_v in session.state.get("last_verdicts") or []:
                try:
                    verdicts.append(SessionVerdict.model_validate(raw_v))
                except Exception:
                    continue

        return AgentChatResponse(
            session_id=session_id,
            reply="\n".join(reply_chunks).strip() or "Assessment completed.",
            trace_id=trace_id,
            model_routing_summary=get_model_routing_table(self._settings),
            verdicts=verdicts,
            pending_confirmation=pending,
        )

    async def _run_deterministic_orchestration(
        self,
        *,
        uid: str,
        session_id: str,
        message: str,
        location_id: str | None,
        unit_system: UnitSystem,
        duration_hours: int,
        trace_id: str,
    ) -> AgentChatResponse:
        """Offline-safe multi-agent tool orchestration preserving identical schemas, HITL, and logs."""
        started = time.perf_counter()
        lower = message.lower()
        log_agent_intent(
            agent_name="SailingCoordinatorAgent",
            user_id=uid,
            session_id=session_id,
            model_id=self._settings.model_fast,
            intent_summary="Triage sailing query via deterministic coordinator",
        )

        # 1. Detect explicit preference / unit / limit modification intent -> HITL confirmation gate
        wind_match = re.search(r"(?:max|limit|gusts?)\s*(?:to|at)?\s*(\d{1,2})", lower)
        dur_match = re.search(r"(\d{1,2})\s*(?:hour|hr)s?", lower)
        wants_pref_change = any(
            kw in lower for kw in ("raise my", "lower my", "change my", "set my", "update my", "switch to")
        )
        if wants_pref_change and (
            wind_match or "imperial" in lower or "metric" in lower or "traditional" in lower or dur_match
        ):
            proposed: dict[str, Any] = {}
            if "imperial" in lower:
                proposed["unit_system"] = "imperial"
            elif "metric" in lower:
                proposed["unit_system"] = "metric"
            elif "traditional" in lower or "knots" in lower:
                proposed["unit_system"] = "traditional"
            if wind_match:
                limit_val = float(wind_match.group(1))
                if "gust" in lower:
                    proposed["hard_max_gust_kn"] = limit_val
                else:
                    proposed["hard_max_wind_kn"] = limit_val
                    proposed["max_wind_kn"] = min(limit_val, 18.0)
            if dur_match and any(w in lower for w in ("default", "session")):
                proposed["default_session_hours"] = max(1, min(12, int(dur_match.group(1))))

            conf_id = f"hitl_{new_id()}"
            pending = PendingConfirmation(
                confirmation_id=conf_id,
                tool_name="update_user_sailing_preferences_confirmed",
                action_title="Confirm Sailing Profile & Safety Limit Update",
                hint=f"Approve updating your saved sailing settings with: {proposed}?",
                risk_level="high" if any("hard_max" in k for k in proposed) else "medium",
                payload={"proposed_changes": proposed},
            )
            self._pending_confirmations[conf_id] = {
                "uid": uid,
                "session_id": session_id,
                "mode": "deterministic",
                "tool_name": "update_user_sailing_preferences_confirmed",
                "proposed_changes": proposed,
            }
            log_tool_intent(
                agent_name="PreferenceManagerAgent",
                tool_name="update_user_sailing_preferences_confirmed",
                tool_args=proposed,
                user_id=uid,
                session_id=session_id,
                purpose="Pause for Human-in-the-Loop approval before mutating sailing limits",
            )
            log_tool_outcome(
                agent_name="PreferenceManagerAgent",
                tool_name="update_user_sailing_preferences_confirmed",
                user_id=uid,
                session_id=session_id,
                status="confirmation_required",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                outcome_matches_intent=True,
                summary="Paused pending explicit user confirmation",
            )
            return AgentChatResponse(
                session_id=session_id,
                reply=(
                    "Before I update your saved sailing thresholds or preferences, please review "
                    "and confirm the proposed changes below. "
                    "Advisory only — not for primary coastal navigation."
                ),
                trace_id=trace_id,
                model_routing_summary=get_model_routing_table(self._settings),
                pending_confirmation=pending,
            )

        # 2. Check for explicitly non-UK venue queries (V1 scope guard)
        if any(non_uk in lower for non_uk in ("marseille", "miami", "sydney", "barcelona", "new york", "croatia")):
            return AgentChatResponse(
                session_id=session_id,
                reply=(
                    "Should-I-Sail V1 is currently scoped strictly to **UK coastal and inland sailing venues** "
                    "(covering all 607 ADMIRALTY UK tidal stations and high-resolution UKMO 2 km forecasts). "
                    "Try a UK spot such as Cowes, Poole Harbour, Plymouth Sound, or Rutland Water! "
                    "Advisory only — not for primary coastal navigation."
                ),
                trace_id=trace_id,
                model_routing_summary=get_model_routing_table(self._settings),
            )

        # 3. Resolve target UK locations from saved favourites or mentioned curated venue
        saved_locs = await self._repo.list_locations(uid)
        target_locs = []
        if location_id:
            loc = await self._repo.get_location(uid, location_id)
            if loc is not None:
                target_locs.append(loc)
        if not target_locs:
            for loc in saved_locs:
                if loc.name.lower().split("(")[0].strip() in lower:
                    target_locs.append(loc)
        if not target_locs and saved_locs:
            target_locs = saved_locs[:2]

        # Also check curated venues mentioned directly in prompt
        if not target_locs:
            matched_curated = [
                v for v in CURATED_UK_VENUES if v.name.lower().split("(")[0].strip() in lower
            ]
            chosen = matched_curated[0] if matched_curated else CURATED_UK_VENUES[0]
            log_tool_intent(
                agent_name="PreferenceManagerAgent",
                tool_name="search_sailing_locales_by_name",
                tool_args={"query": chosen.name},
                user_id=uid,
                session_id=session_id,
                purpose="Resolve UK venue coordinates",
            )
            await search_sailing_locales_by_name(chosen.name, limit=2)
            station_res = await resolve_nearest_uk_tidal_station(chosen.latitude, chosen.longitude)
            from app.domain.schemas import SailingLocation
            from app.domain.units import quantize_locale_key

            is_coastal = bool(station_res.get("is_uk_coastal", False))
            target_locs = [
                SailingLocation(
                    id=f"temp_{quantize_locale_key(chosen.latitude, chosen.longitude)}",
                    name=chosen.name,
                    latitude=chosen.latitude,
                    longitude=chosen.longitude,
                    locale_key=quantize_locale_key(chosen.latitude, chosen.longitude),
                    is_coastal=is_coastal,
                    nearest_station_id=station_res.get("station_id") if is_coastal else None,
                    nearest_station_name=station_res.get("station_name") if is_coastal else None,
                )
            ]

        req_hours = int(dur_match.group(1)) if dur_match else duration_hours
        req_hours = max(1, min(12, req_hours))

        # Retrieve sailing memories
        await retrieve_user_sailing_memories(message, top_k=3)

        verdicts: list[SessionVerdict] = []
        summaries: list[str] = []
        pending_override: PendingConfirmation | None = None

        for loc in target_locs:
            t0 = time.perf_counter()
            log_tool_intent(
                agent_name="WeatherMarineAgent",
                tool_name="fetch_marine_and_wind_forecast_cached",
                tool_args={"latitude": loc.latitude, "longitude": loc.longitude, "is_coastal": loc.is_coastal},
                user_id=uid,
                session_id=session_id,
                purpose=f"Fetch 24h cached weather/marine forecast for {loc.name}",
            )
            wx_tool = await fetch_marine_and_wind_forecast_cached(
                latitude=loc.latitude, longitude=loc.longitude, is_coastal=loc.is_coastal
            )
            log_tool_outcome(
                agent_name="WeatherMarineAgent",
                tool_name="fetch_marine_and_wind_forecast_cached",
                user_id=uid,
                session_id=session_id,
                status=str(wx_tool.get("status", "ok")),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                cache_hit=wx_tool.get("weather_cache_hit"),
                outcome_matches_intent=wx_tool.get("status") == "ok",
            )

            if loc.is_coastal and loc.nearest_station_id:
                t1 = time.perf_counter()
                log_tool_intent(
                    agent_name="TidalAnalysisAgent",
                    tool_name="fetch_uk_tidal_events_cached",
                    tool_args={"station_id": loc.nearest_station_id},
                    user_id=uid,
                    session_id=session_id,
                    purpose=f"Fetch 24h cached UKHO tidal events for {loc.name}",
                )
                tide_tool = await fetch_uk_tidal_events_cached(station_id=loc.nearest_station_id)
                log_tool_outcome(
                    agent_name="TidalAnalysisAgent",
                    tool_name="fetch_uk_tidal_events_cached",
                    user_id=uid,
                    session_id=session_id,
                    status=str(tide_tool.get("status", "ok")),
                    latency_ms=(time.perf_counter() - t1) * 1000.0,
                    cache_hit=tide_tool.get("cache_hit"),
                    outcome_matches_intent=tide_tool.get("status") == "ok",
                )

            t2 = time.perf_counter()
            log_tool_intent(
                agent_name="SessionScoringAgent",
                tool_name="evaluate_sailing_session_window",
                tool_args={"location_name": loc.name, "duration_hours": req_hours, "unit_system": unit_system.value},
                user_id=uid,
                session_id=session_id,
                purpose=f"Compute deterministic {req_hours}h sailing verdict for {loc.name}",
            )
            eval_res = await evaluate_sailing_session_window(
                location_name=loc.name,
                latitude=loc.latitude,
                longitude=loc.longitude,
                is_coastal=loc.is_coastal,
                station_id=loc.nearest_station_id,
                duration_hours=req_hours,
                unit_system=unit_system.value,
            )
            log_tool_outcome(
                agent_name="SessionScoringAgent",
                tool_name="evaluate_sailing_session_window",
                user_id=uid,
                session_id=session_id,
                status=str(eval_res.get("status", "ok")),
                latency_ms=(time.perf_counter() - t2) * 1000.0,
                cache_hit=eval_res.get("cache_hit"),
                outcome_matches_intent=eval_res.get("status") == "ok",
            )
            if eval_res.get("status") == "ok" and "verdict" in eval_res:
                v = SessionVerdict.model_validate(eval_res["verdict"])
                verdicts.append(v)
                alert_str = ""
                if v.evolution_alerts:
                    alert_str = " Key evolution: " + "; ".join(a.title for a in v.evolution_alerts) + "."
                summaries.append(f"• {v.summary}{alert_str}")

                if v.safety_flags and any(w in lower for w in ("plan anyway", "go anyway", "override")):
                    conf_id = f"ovr_{new_id()}"
                    pending_override = PendingConfirmation(
                        confirmation_id=conf_id,
                        tool_name="acknowledge_severe_weather_override_confirmed",
                        action_title="Severe Weather Safety Acknowledgement Required",
                        hint=f"Hazards forecast at {v.location_name}: {'; '.join(v.safety_flags[:2])}. Confirm you acknowledge these risks?",
                        risk_level="high",
                        payload={"location_name": v.location_name, "hazards": v.safety_flags},
                    )
                    self._pending_confirmations[conf_id] = {
                        "uid": uid,
                        "session_id": session_id,
                        "mode": "deterministic",
                        "tool_name": "acknowledge_severe_weather_override_confirmed",
                        "location_name": v.location_name,
                        "hazards": v.safety_flags,
                    }

        reply_body = "\n".join(summaries) if summaries else (
            "I couldn't retrieve live forecast data right now. Please check your saved UK locations on the dashboard."
        )
        full_reply = f"{reply_body}\n\nSafety Notice: Advisory only — not for primary coastal navigation."

        # Trigger async non-blocking memory consolidation
        self._memory_worker.schedule_consolidation(uid, message, full_reply)

        log_agent_outcome(
            agent_name="SailingCoordinatorAgent",
            user_id=uid,
            session_id=session_id,
            model_id=self._settings.model_reasoning,
            status="ok",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            outcome_matches_intent=True,
        )

        return AgentChatResponse(
            session_id=session_id,
            reply=full_reply,
            trace_id=trace_id,
            model_routing_summary=get_model_routing_table(self._settings),
            verdicts=verdicts,
            pending_confirmation=pending_override,
        )

    async def handle_confirmation(
        self,
        *,
        uid: str,
        session_id: str,
        confirmation_id: str,
        approved: bool,
    ) -> AgentChatResponse:
        """Resume a Human-in-the-Loop paused tool call after explicit sailor Approve/Cancel."""
        with self._tracer.start_as_current_span("adk.agent.hitl_confirm"):
            trace_id, _ = current_trace_context()
            pending = self._pending_confirmations.pop(confirmation_id, None)
            if pending is None or pending.get("uid") != uid:
                return AgentChatResponse(
                    session_id=session_id,
                    reply="That confirmation request was not found or has already been processed.",
                    trace_id=trace_id,
                    model_routing_summary=get_model_routing_table(self._settings),
                )

            tool_name = str(pending.get("tool_name", ""))
            if not approved:
                return AgentChatResponse(
                    session_id=session_id,
                    reply=(
                        "Action cancelled. Your existing sailing preferences and safety thresholds "
                        "remain unchanged. Advisory only — not for primary coastal navigation."
                    ),
                    trace_id=trace_id,
                    model_routing_summary=get_model_routing_table(self._settings),
                )

            if tool_name == "update_user_sailing_preferences_confirmed":
                proposed = dict(pending.get("proposed_changes") or {})
                res = await update_user_sailing_preferences_confirmed(
                    unit_system=proposed.get("unit_system"),
                    default_session_hours=proposed.get("default_session_hours"),
                    min_wind_kn=proposed.get("min_wind_kn"),
                    max_wind_kn=proposed.get("max_wind_kn"),
                    hard_max_wind_kn=proposed.get("hard_max_wind_kn"),
                    hard_max_gust_kn=proposed.get("hard_max_gust_kn"),
                    tool_context=None,
                )
                # Ensure update persists against the authenticated uid
                profile = await self._repo.get_profile(uid) or UserProfile(uid=uid)
                if res.get("status") == "ok" and "profile" in res:
                    saved = UserProfile.model_validate({**res["profile"], "uid": uid})
                    await self._repo.save_profile(saved)
                return AgentChatResponse(
                    session_id=session_id,
                    reply=(
                        f"Confirmed and saved your updated sailing profile ({proposed}) for {profile.display_name}. "
                        "Advisory only — not for primary coastal navigation."
                    ),
                    trace_id=trace_id,
                    model_routing_summary=get_model_routing_table(self._settings),
                )

            if tool_name == "acknowledge_severe_weather_override_confirmed":
                loc_name = str(pending.get("location_name", "your venue"))
                return AgentChatResponse(
                    session_id=session_id,
                    reply=(
                        f"Safety risks acknowledged for {loc_name}. Keep reefing options ready, file a "
                        "shore-side float plan, monitor VHF Ch 16 / UK Coastguard forecasts, and abort "
                        "early if gusts build further. Advisory only — not for primary coastal navigation."
                    ),
                    trace_id=trace_id,
                    model_routing_summary=get_model_routing_table(self._settings),
                )

            return AgentChatResponse(
                session_id=session_id,
                reply="Confirmation recorded. Advisory only — not for primary coastal navigation.",
                trace_id=trace_id,
                model_routing_summary=get_model_routing_table(self._settings),
            )
