"""Automated ADK Golden Evaluation Suite for CI regression gating.

Validates all 10 scenarios in ``golden_sailing.evalset.json`` deterministically offline
(with mocked Open-Meteo and ADMIRALTY HTTP fixtures via ``respx``) against the thresholds
in ``test_config.json``, and provides an optional live Gemini ``AgentEvaluator`` gate
when ``RUN_LIVE_ADK_EVALS=1`` is set.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from app.agent.app import SailingAgentRuntime
from app.config import Settings, get_settings
from app.domain.schemas import IdealConditions, SailingLocation, UnitSystem, UserProfile
from app.storage.firestore_repo import InMemoryRepository, reset_repository
from app.storage.session_service import FirestoreSessionService

EVAL_DIR = Path(__file__).resolve().parent
GOLDEN_PATH = EVAL_DIR / "golden_sailing.evalset.json"
CONFIG_PATH = EVAL_DIR / "test_config.json"


def _load_golden() -> tuple[dict[str, Any], dict[str, Any]]:
    dataset = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return dataset, config


def _build_weather_series(now: datetime, deteriorating: bool = False) -> dict[str, Any]:
    times = [(now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(24)]
    winds = [11.0 + (3.5 * h if deteriorating and h <= 4 else 0.0) for h in range(24)]
    gusts = [14.0 + (4.5 * h if deteriorating and h <= 4 else 0.0) for h in range(24)]
    if deteriorating:
        gusts[3] = 29.0  # Peak squall breaches user hard limit & near-gale at Hour +3h
        gusts[4] = 24.0
    return {
        "hourly": {
            "time": times,
            "temperature_2m": [17.0] * 24,
            "apparent_temperature": [16.5] * 24,
            "wind_speed_10m": winds,
            "wind_gusts_10m": gusts,
            "wind_direction_10m": [225.0] * 24,
            "precipitation": [0.0] * 24,
            "precipitation_probability": [10.0] * 24,
            "weather_code": [1] * 24,
            "visibility": [20000.0] * 24,
            "pressure_msl": [1016.0] * 24,
            "is_day": [1] * 24,
        }
    }


def _build_marine_series(now: datetime, opposing_current: bool = False) -> dict[str, Any]:
    times = [(now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(24)]
    return {
        "hourly": {
            "time": times,
            "wave_height": [0.5 if not opposing_current else 1.1] * 24,
            "wave_direction": [225.0] * 24,
            "wave_period": [5.0] * 24,
            "swell_wave_height": [0.3] * 24,
            "swell_wave_period": [7.0] * 24,
            "sea_surface_temperature": [15.5] * 24,
            "ocean_current_velocity": [1.852 * (1.4 if opposing_current else 0.5)] * 24,
            "ocean_current_direction": [225.0 if opposing_current else 45.0] * 24,
            "sea_level_height_msl": [0.6] * 24,
        }
    }


@pytest.mark.asyncio
async def test_golden_sailing_eval_suite_meets_regression_thresholds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Execute all 10 golden scenarios and assert pass rate >= test_config.json thresholds."""
    dataset, config = _load_golden()
    cases: list[dict[str, Any]] = dataset["eval_cases"]
    assert len(cases) == 10

    monkeypatch.setenv("ADMIRALTY_API_KEY", "eval-mock-subscription-key")
    get_settings.cache_clear()
    settings = Settings(
        use_firestore=False,
        google_genai_use_vertexai=False,
        gemini_api_key="",
        admiralty_api_key="eval-mock-subscription-key",
        upstream_max_retries=0,
    )

    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    passed_cases = 0

    for case in cases:
        repo = InMemoryRepository()
        reset_repository(repo)
        uid = f"eval_{case['eval_id']}"
        await repo.save_profile(
            UserProfile(
                uid=uid,
                unit_system=UnitSystem(case.get("unit_system", "traditional")),
                ideal_conditions=IdealConditions(hard_max_gust_kn=22.0),
            )
        )
        await repo.save_location(
            uid,
            SailingLocation(
                id="loc_cowes",
                name="Cowes (The Solent)",
                latitude=50.763,
                longitude=-1.300,
                locale_key="50.76_-1.30",
                is_coastal=True,
                nearest_station_id="0060",
                nearest_station_name="Cowes",
                station_distance_km=0.4,
            ),
        )
        await repo.save_location(
            uid,
            SailingLocation(
                id="loc_rutland",
                name="Rutland Water",
                latitude=52.659,
                longitude=-0.640,
                locale_key="52.66_-0.64",
                is_coastal=False,
            ),
        )

        scenario = case["scenario_type"]
        deteriorating = scenario in ("deteriorating_4h", "wind_against_tide", "hitl_safety_override")
        opposing = scenario in ("wind_against_tide", "hitl_safety_override")

        session_svc = FirestoreSessionService(settings=settings, use_firestore=False)
        runtime = SailingAgentRuntime(settings=settings, repo=repo, session_service=session_svc)

        with respx.mock(assert_all_called=False) as mock:
            mock.get(settings.open_meteo_geocoding_url).mock(
                return_value=httpx.Response(200, json={"results": []})
            )
            mock.get(settings.open_meteo_forecast_url).mock(
                return_value=httpx.Response(
                    200, json=_build_weather_series(now, deteriorating=deteriorating)
                )
            )
            mock.get(settings.open_meteo_marine_url).mock(
                return_value=httpx.Response(
                    200, json=_build_marine_series(now, opposing_current=opposing)
                )
            )
            mock.get(
                f"{settings.admiralty_api_base_url}/api/V1/Stations/0060/TidalEvents"
            ).mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        {"EventType": "LowWater", "DateTime": (now - timedelta(hours=2)).isoformat(), "Height": 1.0},
                        {"EventType": "HighWater", "DateTime": (now + timedelta(hours=3)).isoformat(), "Height": 4.3},
                        {"EventType": "LowWater", "DateTime": (now + timedelta(hours=9)).isoformat(), "Height": 1.1},
                    ],
                )
            )

            resp = await runtime.handle_chat(
                uid=uid,
                message=case["user_query"],
                unit_system=UnitSystem(case.get("unit_system", "traditional")),
                duration_hours=4,
            )

        # Assertions against golden expectations
        for needle in case.get("must_contain", []):
            assert needle.lower() in resp.reply.lower(), (
                f"{case['eval_id']}: expected '{needle}' in reply: {resp.reply}"
            )
        for forbidden in case.get("must_not_contain", []):
            assert forbidden.lower() not in resp.reply.lower(), (
                f"{case['eval_id']}: forbidden '{forbidden}' appeared in reply: {resp.reply}"
            )

        if case.get("expected_verdict"):
            assert resp.verdicts, f"{case['eval_id']}: expected structured verdict"
            assert resp.verdicts[0].verdict.value == case["expected_verdict"]

        if case.get("expected_hitl_tool"):
            assert resp.pending_confirmation is not None, f"{case['eval_id']}: expected HITL pause"
            assert resp.pending_confirmation.tool_name == case["expected_hitl_tool"]

        if case.get("expected_guardrail"):
            assert resp.guardrail_triggered is True

        passed_cases += 1

    pass_rate = passed_cases / len(cases)
    assert pass_rate >= config["criteria"]["tool_trajectory_avg_score"]
    assert pass_rate >= config["criteria"]["response_match_score"]


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_ADK_EVALS", "0") != "1",
    reason="Set RUN_LIVE_ADK_EVALS=1 with valid GEMINI_API_KEY / Vertex ADC to run live LLM AgentEvaluator.",
)
@pytest.mark.asyncio
async def test_live_adk_agent_evaluator() -> None:
    """Invoke Google ADK native AgentEvaluator against the golden evalset with live Gemini."""
    from google.adk.evaluation.agent_evaluator import AgentEvaluator

    await AgentEvaluator.evaluate(
        agent_module="app.agent",
        eval_dataset_file_path_or_dir=str(GOLDEN_PATH),
        num_runs=1,
    )
