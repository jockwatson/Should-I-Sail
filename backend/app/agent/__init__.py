"""Google ADK agent package entrypoint (discoverable by ``adk eval`` and ``adk web``)."""

from app.agent.app import build_adk_app
from app.agent.coordinator import build_coordinator_agent

root_agent = build_coordinator_agent()
adk_app = build_adk_app()

__all__ = ["root_agent", "adk_app", "build_coordinator_agent", "build_adk_app"]
