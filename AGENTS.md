# AGENTS.md — Should-I-Sail Repository Instructions

Evergreen engineering conventions, verification commands, and non-negotiable boundaries for coding agents and contributors working on **Should-I-Sail**.

## Project Overview

**Should-I-Sail** is a UK coastal and inland agentic sailing advisor built with **Google ADK (Python)**, **FastAPI**, **React + TypeScript**, **Firebase Authentication**, and **Cloud Firestore**, packaged into a **single Google Cloud Run container**.

Read the split specifications before editing:
- Application, API, UI, Auth, and 24-hour Firestore Cache Spec: `docs/APP_SPEC.md`
- Multi-Agent, Tool Manifests, Memory, Guardrails, Observability, and Eval Spec: `docs/AGENT_SPEC.md`

## Commands & Verification Gates

Run these before marking any task complete:

```bash
# Backend lint (enforces T201: zero bare print()), typecheck, unit & integration tests
cd backend && ruff check . && mypy app && pytest tests/unit tests/integration -v

# ADK Agent Evaluation Suite (offline mocked fixtures)
cd backend && pytest tests/evals/test_agent_evals.py -v

# Frontend typecheck, unit tests & production bundle
cd frontend && npm run typecheck && npm test -- --run && npm run build

# Terraform validation (when infra/terraform changes)
cd infra/terraform && terraform init -backend=false && terraform validate
```

## Architecture & Conventions

- **Canonical Internal Units:** All persisted user thresholds, cached environmental payloads, and deterministic calculations use **knots (`kn`)**, **Celsius (`°C`)**, **metres (`m`)**, **kilometres (`km`)**, and **UTC ISO-8601 timestamps**. Display conversions (`traditional`, `imperial`, `metric`) occur exclusively via `backend/app/domain/units.py` and `frontend/src/utils/units.ts`.
- **UK V1 Geographic Scope:** Coordinates must lie within the UK bounding box (`lat 49.5..61.0`, `lon -8.6..2.1`). Out-of-scope queries return `LOCATION_OUTSIDE_UK_V1_SCOPE`.
- **Deterministic Math, Agentic Synthesis:** Never rely on LLM arithmetic for unit conversions, tide interpolation, or threshold checks. Always route numeric assessments through `backend/app/domain/scoring.py` via `evaluate_sailing_session_window`.
- **Structured Logging Only:** Use `app.observability.logging.get_logger(__name__)` (`structlog` JSON). Bare `print()` calls are forbidden (`ruff` rule `T201`).
- **PII Redaction:** Every log entry, trace attribute, and long-term memory write must pass through `PIIRedactor`.

## Decision Rules & Boundaries

### Always
- Include Google-style docstrings, strict Pydantic v2 input/output schemas, and structured `ToolError` recovery hints on every ADK tool.
- Emit paired `agent.tool.intent` and `agent.tool.outcome` events for tool invocations.
- Enforce Firebase `uid` ownership isolation on every user-scoped API route and ADK tool.
- Preserve 24-hour locale/station caching (`expiresAt = fetchedAt + 24h`) for ADMIRALTY and Open-Meteo data.

### Ask First
- Changing Firestore collection schemas or `infra/firestore.rules`.
- Adding paid external dependencies or changing Gemini model families.
- Running live `terraform apply` against a billed Google Cloud project.

### Never
- **NEVER commit, hardcode, print, or log any API key, Firebase service account JSON, or secret** (especially the ADMIRALTY `ShouldISail` key or Gemini API keys). Secrets must come from Google Cloud Secret Manager or a gitignored local `.env`.
- Never include Google-internal code, URLs, or private customer data anywhere in this public repository.
- Never bypass ADK `ToolConfirmation` (HITL) hooks for profile mutations, severe-weather safety overrides, or forced cache refreshes.
