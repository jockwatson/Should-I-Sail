"""Conversational Google ADK Agent chat, SSE streaming, and HITL confirmation routes."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.agent.app import SailingAgentRuntime
from app.auth import AuthenticatedUser, get_current_user
from app.domain.schemas import AgentChatResponse, ChatConfirmRequest, ChatRequest
from app.storage.firestore_repo import get_repository

router = APIRouter(prefix="/api/v1/chat", tags=["agent"])

_RUNTIME_SINGLETON: SailingAgentRuntime | None = None


def get_agent_runtime() -> SailingAgentRuntime:
    """Return singleton SailingAgentRuntime wired to active repository & session service."""
    global _RUNTIME_SINGLETON
    if _RUNTIME_SINGLETON is None:
        _RUNTIME_SINGLETON = SailingAgentRuntime(repo=get_repository())
    return _RUNTIME_SINGLETON


def reset_agent_runtime(runtime: SailingAgentRuntime | None = None) -> None:
    """Reset runtime singleton (used in isolated tests)."""
    global _RUNTIME_SINGLETON
    _RUNTIME_SINGLETON = runtime


@router.post("", response_model=AgentChatResponse)
async def chat_with_skipper(
    body: ChatRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    runtime: Annotated[SailingAgentRuntime, Depends(get_agent_runtime)],
) -> AgentChatResponse:
    """Invoke the Google ADK multi-agent sailing advisor and return structured response + HITL state."""
    return await runtime.handle_chat(
        uid=user.uid,
        message=body.message,
        session_id=body.session_id,
        location_id=body.location_id,
        unit_system=body.unit_system,
        duration_hours=body.duration_hours,
    )


@router.post("/stream")
async def chat_with_skipper_stream(
    body: ChatRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    runtime: Annotated[SailingAgentRuntime, Depends(get_agent_runtime)],
) -> StreamingResponse:
    """Server-Sent Events (SSE) stream of the Google ADK sailing advisor response."""

    async def _event_generator() -> AsyncIterator[str]:
        yield f"event: status\ndata: {json.dumps({'stage': 'coordinating'})}\n\n"
        response = await runtime.handle_chat(
            uid=user.uid,
            message=body.message,
            session_id=body.session_id,
            location_id=body.location_id,
            unit_system=body.unit_system,
            duration_hours=body.duration_hours,
        )
        yield f"event: message\ndata: {json.dumps(response.model_dump(mode='json'))}\n\n"
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(_event_generator(), media_type="text/event-stream")


@router.post("/confirm", response_model=AgentChatResponse)
async def confirm_hitl_action(
    body: ChatConfirmRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    runtime: Annotated[SailingAgentRuntime, Depends(get_agent_runtime)],
) -> AgentChatResponse:
    """Approve or cancel a Human-in-the-Loop paused ADK tool confirmation."""
    return await runtime.handle_confirmation(
        uid=user.uid,
        session_id=body.session_id,
        confirmation_id=body.confirmation_id,
        approved=body.approved,
    )
