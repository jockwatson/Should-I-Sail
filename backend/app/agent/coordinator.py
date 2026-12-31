"""Root Google ADK Coordinator Agent for Should-I-Sail."""

from __future__ import annotations

from google.adk.agents import LlmAgent

from app.agent.prompts import COORDINATOR_CONSTITUTION
from app.agent.subagents import build_assessment_pipeline, build_preference_manager_agent
from app.agent.tools import retrieve_user_sailing_memories
from app.config import Settings, get_settings


def build_coordinator_agent(settings: Settings | None = None) -> LlmAgent:
    """Build the root ``SailingCoordinatorAgent`` orchestrating specialized ADK sub-agents."""
    cfg = settings or get_settings()
    assessment_pipeline = build_assessment_pipeline(cfg)
    preference_agent = build_preference_manager_agent(cfg)

    return LlmAgent(
        name="SailingCoordinatorAgent",
        model=cfg.model_fast,
        description=(
            "Root coordinator for Should-I-Sail. Triages UK sailing queries, recalls personal "
            "sailing memories, and delegates to SailingAssessmentPipeline or PreferenceManagerAgent."
        ),
        instruction=COORDINATOR_CONSTITUTION,
        tools=[retrieve_user_sailing_memories],
        sub_agents=[assessment_pipeline, preference_agent],
    )


def get_model_routing_table(settings: Settings | None = None) -> dict[str, str]:
    """Return explicit strategic model routing map for observability and UI display."""
    cfg = settings or get_settings()
    return {
        "SailingCoordinatorAgent": cfg.model_fast,
        "WeatherMarineAgent": cfg.model_fast,
        "TidalAnalysisAgent": cfg.model_fast,
        "PreferenceManagerAgent": cfg.model_fast,
        "LlmEventSummarizer": cfg.model_fast,
        "SessionScoringAgent": cfg.model_reasoning,
        "SafetyVerifierAgent": cfg.model_reasoning,
    }
