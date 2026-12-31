"""Unit tests for ADK tool docstrings, strict Pydantic schemas, guided error hints, and HITL."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from app.agent.tools import (
    acknowledge_severe_weather_override_confirmed,
    evaluate_sailing_session_window,
    fetch_marine_and_wind_forecast_cached,
    fetch_uk_tidal_events_cached,
    resolve_nearest_uk_tidal_station,
    retrieve_user_sailing_memories,
    search_sailing_locales_by_name,
    update_user_sailing_preferences_confirmed,
)
from app.storage.firestore_repo import InMemoryRepository, reset_repository


@dataclass
class _FakeConfirmation:
    confirmed: bool


@dataclass
class _FakeToolContext:
    state: dict[str, Any] = field(default_factory=lambda: {"user_id": "sailor-1"})
    tool_confirmation: _FakeConfirmation | None = None
    requested_hints: list[tuple[str | None, Any]] = field(default_factory=list)

    def request_confirmation(self, *, hint: str | None = None, payload: Any | None = None) -> None:
        self.requested_hints.append((hint, payload))


def test_all_adk_tools_have_comprehensive_docstrings_and_specific_names() -> None:
    tools = [
        search_sailing_locales_by_name,
        resolve_nearest_uk_tidal_station,
        fetch_uk_tidal_events_cached,
        fetch_marine_and_wind_forecast_cached,
        evaluate_sailing_session_window,
        retrieve_user_sailing_memories,
        update_user_sailing_preferences_confirmed,
        acknowledge_severe_weather_override_confirmed,
    ]
    for fn in tools:
        assert fn.__doc__ is not None and len(fn.__doc__) > 120
        assert "Args:" in fn.__doc__
        assert "Returns:" in fn.__doc__
        assert "_" in fn.__name__ and len(fn.__name__) >= 20


@pytest.mark.asyncio
async def test_guided_error_recovery_for_non_uk_inland_and_out_of_range() -> None:
    reset_repository(InMemoryRepository())

    non_uk = await resolve_nearest_uk_tidal_station(43.296, 5.369)
    assert non_uk["status"] == "error"
    assert non_uk["error_code"] == "LOCATION_OUTSIDE_UK_V1_SCOPE"
    assert "UK" in non_uk["recovery_hint"]

    inland = await resolve_nearest_uk_tidal_station(52.659, -0.640)
    assert inland["status"] == "error"
    assert inland["error_code"] == "NO_UK_STATION_WITHIN_RANGE"
    assert "INLAND" in inland["recovery_hint"]

    far_future = await evaluate_sailing_session_window(
        location_name="Cowes",
        latitude=50.763,
        longitude=-1.300,
        start_iso_utc="2028-01-01T10:00:00Z",
    )
    assert far_future["status"] == "error"
    assert far_future["error_code"] == "WINDOW_OUT_OF_FORECAST_RANGE"
    assert "6 days" in far_future["recovery_hint"]


@pytest.mark.asyncio
async def test_hitl_tool_confirmation_pauses_then_applies_or_cancels() -> None:
    repo = InMemoryRepository()
    reset_repository(repo)

    # First call: no confirmation yet -> calls request_confirmation and pauses without saving
    ctx_pending = _FakeToolContext()
    res_pause = await update_user_sailing_preferences_confirmed(
        hard_max_gust_kn=30.0,
        unit_system="imperial",
        tool_context=ctx_pending,  # type: ignore[arg-type]
    )
    assert res_pause["status"] == "confirmation_required"
    assert len(ctx_pending.requested_hints) == 1
    assert await repo.get_profile("sailor-1") is None

    # Rejected by user -> keeps existing settings untouched
    ctx_reject = _FakeToolContext(tool_confirmation=_FakeConfirmation(confirmed=False))
    res_reject = await update_user_sailing_preferences_confirmed(
        hard_max_gust_kn=30.0,
        unit_system="imperial",
        tool_context=ctx_reject,  # type: ignore[arg-type]
    )
    assert res_reject["status"] == "cancelled_by_user"
    assert await repo.get_profile("sailor-1") is None

    # Approved by user -> persists cleanly
    ctx_approve = _FakeToolContext(tool_confirmation=_FakeConfirmation(confirmed=True))
    res_ok = await update_user_sailing_preferences_confirmed(
        hard_max_gust_kn=30.0,
        unit_system="imperial",
        tool_context=ctx_approve,  # type: ignore[arg-type]
    )
    assert res_ok["status"] == "ok"
    saved = await repo.get_profile("sailor-1")
    assert saved is not None
    assert saved.ideal_conditions.hard_max_gust_kn == 30.0
    assert saved.unit_system.value == "imperial"
