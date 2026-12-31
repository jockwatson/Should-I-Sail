"""Composable Google ADK sub-agents with Strategic Model Routing.

Topology:
- ``EnvironmentalDataGatherer`` (``ParallelAgent``):
    * ``WeatherMarineAgent`` (``MODEL_FAST``)
    * ``TidalAnalysisAgent`` (``MODEL_FAST``)
- ``SailingAssessmentPipeline`` (``SequentialAgent``):
    1. ``EnvironmentalDataGatherer``
    2. ``SessionScoringAgent`` (``MODEL_REASONING``)
    3. ``SafetyVerifierAgent`` (``MODEL_REASONING``)
- ``PreferenceManagerAgent`` (``MODEL_FAST`` + HITL ``ToolConfirmation``)
"""

from __future__ import annotations

from google.adk.agents import LlmAgent, ParallelAgent, SequentialAgent

from app.agent.prompts import (
    PREFERENCE_MANAGER_INSTRUCTION,
    SAFETY_VERIFIER_INSTRUCTION,
    SESSION_SCORING_INSTRUCTION,
    TIDAL_ANALYSIS_INSTRUCTION,
    WEATHER_MARINE_INSTRUCTION,
)
from app.agent.tools import (
    acknowledge_severe_weather_override_confirmed,
    evaluate_sailing_session_window,
    fetch_marine_and_wind_forecast_cached,
    fetch_uk_tidal_events_cached,
    resolve_nearest_uk_tidal_station,
    search_sailing_locales_by_name,
    update_user_sailing_preferences_confirmed,
)
from app.config import Settings, get_settings


def build_assessment_pipeline(settings: Settings | None = None) -> SequentialAgent:
    """Construct the Parallel -> Sequential sailing condition assessment pipeline."""
    cfg = settings or get_settings()

    weather_marine_agent = LlmAgent(
        name="WeatherMarineAgent",
        model=cfg.model_fast,
        description="Retrieves 24-hour cached Open-Meteo UKMO Forecast and Marine Weather data for UK venues.",
        instruction=WEATHER_MARINE_INSTRUCTION,
        tools=[fetch_marine_and_wind_forecast_cached],
        output_key="weather_marine_brief",
    )

    tidal_analysis_agent = LlmAgent(
        name="TidalAnalysisAgent",
        model=cfg.model_fast,
        description="Resolves the nearest UKHO ADMIRALTY tidal station and fetches 24-hour cached High/Low Water events.",
        instruction=TIDAL_ANALYSIS_INSTRUCTION,
        tools=[resolve_nearest_uk_tidal_station, fetch_uk_tidal_events_cached],
        output_key="tidal_brief",
    )

    environmental_gatherer = ParallelAgent(
        name="EnvironmentalDataGatherer",
        description="Concurrently gathers weather/marine forecasts and UKHO tidal predictions.",
        sub_agents=[weather_marine_agent, tidal_analysis_agent],
    )

    session_scoring_agent = LlmAgent(
        name="SessionScoringAgent",
        model=cfg.model_reasoning,
        description="Runs deterministic multi-hour session scoring and synthesizes 4-hour evolution analysis.",
        instruction=SESSION_SCORING_INSTRUCTION,
        tools=[evaluate_sailing_session_window],
        output_key="draft_verdict_brief",
    )

    safety_verifier_agent = LlmAgent(
        name="SafetyVerifierAgent",
        model=cfg.model_reasoning,
        description="Self-evaluates grounding, unit fidelity, safety warnings, and triggers HITL on NO_GO override requests.",
        instruction=SAFETY_VERIFIER_INSTRUCTION,
        tools=[acknowledge_severe_weather_override_confirmed],
        output_key="verified_sailing_response",
    )

    return SequentialAgent(
        name="SailingAssessmentPipeline",
        description=(
            "End-to-end UK sailing condition assessment workflow: parallel environmental data "
            "gathering -> deterministic scoring & synthesis -> safety self-evaluation."
        ),
        sub_agents=[environmental_gatherer, session_scoring_agent, safety_verifier_agent],
    )


def build_preference_manager_agent(settings: Settings | None = None) -> LlmAgent:
    """Construct the PreferenceManagerAgent for UK venue search and HITL-confirmed profile edits."""
    cfg = settings or get_settings()
    return LlmAgent(
        name="PreferenceManagerAgent",
        model=cfg.model_fast,
        description=(
            "Searches UK coastal & inland venues and updates sailor ideal conditions, unit presets, "
            "and default session duration with explicit Human-in-the-Loop approval."
        ),
        instruction=PREFERENCE_MANAGER_INSTRUCTION,
        tools=[search_sailing_locales_by_name, update_user_sailing_preferences_confirmed],
        output_key="preference_result",
    )
