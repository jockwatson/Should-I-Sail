# Should-I-Sail

**Should-I-Sail** is an agentic UK coastal and inland sailing advisor built with **Google Agent Development Kit (ADK)**, **FastAPI**, **React + TypeScript**, **Firebase Authentication**, and **Cloud Firestore**, packaged as a **single Google Cloud Run container**.

Sailors select one or more favourite UK sailing venues (coastal bays/harbours or inland reservoirs/lakes), establish their ideal wind, gust, temperature, sea state, and coastal tidal conditions, and get a fast **GO / MARGINAL / NO-GO** assessment across an entire sailing session (**4 hours by default**, adjustable `1–12h`)—explicitly highlighting how conditions will evolve from launch to return.

> **Safety Disclaimer:** Should-I-Sail is **advisory only and not for primary coastal navigation**. Always verify official UKHO tide tables, UK Met Office inshore waters forecasts, and local harbour notices before launching.

---

## Core Capabilities

- **UK Coastal & Inland Venues (V1 Scope):** Automatically binds coastal UK spots within 30 km to the nearest of the **607 ADMIRALTY UKHO tidal stations** and cleanly switches to inland mode (omitting tides and waves) for UK lakes and reservoirs such as Rutland Water, Grafham Water, or Lake Windermere. Non-UK queries return a clean guided scope error (`LOCATION_OUTSIDE_UK_V1_SCOPE`).
- **4-Hour Session Evolution Analysis:** Deterministic hour-by-hour scoring across `[T+0, T+N]` detects building wind, gust limit breaches mid-session, cooling air temperatures, sunset/darkness, sinusoidal/Rule-of-Twelfths tidal height changes, drying depths, and **wind-against-tide chop risk**—and suggests a better daylight window within 48 hours when conditions are `MARGINAL` or `NO_GO`.
- **Instant Lossless Unit Switching:** Stores all user preferences and forecasts in canonical units (`kn`, `°C`, `m`, `km`, `UTC`) and converts instantaneously across **Traditional / Nautical** (`kn` + Beaufort, `°C`, `m`, `nm`), **Imperial** (`mph`, `°F`, `ft`, `mi`), and **Metric** (`km/h`, `°C`, `m`, `km`) with zero extra API calls.
- **24-Hour Shared Locale Caching:** Quantizes coordinates to a ~1.1 km locale bucket (`{lat:.2f}_{lon:.2f}`) and shares 7-day forecasts & ADMIRALTY tidal predictions in Cloud Firestore with native **24-hour TTL** expiration (`expires_at`), stale-cache fallback (`<48h`) on upstream errors, and a 60-minute force-refresh cooldown.
- **Google ADK Multi-Agent Advisor ("Skipper AI"):** Composable Coordinator -> `ParallelAgent` (Weather/Marine + Tides) -> `SequentialAgent` (Deterministic Scoring + Self-Eval Safety Verifier) + `PreferenceManagerAgent`, with Human-in-the-Loop approval cards before changing safety limits or acknowledging severe weather hazards.

---

## Architecture

```mermaid
flowchart TB
    User["UK Sailor (Browser / Mobile Web)"]

    subgraph SingleContainer["Google Cloud Run (Single Container: FastAPI + React SPA)"]
        SPA["React + TypeScript Maritime UI (Unit Switcher, 4h Charts, HITL Chat)"]
        Auth["Firebase ID Token Auth Middleware"]
        Scoring["Deterministic 4h Scoring & Tidal Interpolation Engine"]

        subgraph ADK["Google ADK Multi-Agent App (Compaction + Context Cache + Guardrails)"]
            Coord["SailingCoordinatorAgent (gemini-3.5-flash-lite)"]
            Pref["PreferenceManagerAgent (gemini-3.5-flash-lite + HITL)"]
            subgraph Pipeline["SailingAssessmentPipeline (SequentialAgent)"]
                subgraph Parallel["EnvironmentalDataGatherer (ParallelAgent)"]
                    WxAg["WeatherMarineAgent (gemini-3.5-flash-lite)"]
                    TideAg["TidalAnalysisAgent (gemini-3.5-flash-lite)"]
                end
                ScoreAg["SessionScoringAgent (gemini-3.8-flash)"]
                SafeAg["SafetyVerifierAgent (gemini-3.8-flash)"]
            end
            AsyncMem["Async Memory Consolidator (Non-Blocking)"]
        end
    end

    subgraph GCP["Google Cloud & Firebase"]
        FS["Cloud Firestore (Users, Locations, Sessions, Vector Memories, 24h TTL Cache)"]
        SM["Google Cloud Secret Manager (ADMIRALTY_API_KEY)"]
        Obs["Cloud Logging (JSON) + Cloud Trace (OTel) + Cloud DLP"]
    end

    subgraph APIs["External Data Sources"]
        UKHO["ADMIRALTY UK Tidal API (Discovery V1)"]
        OMF["Open-Meteo Forecast API (UKMO UK 2 km)"]
        OMM["Open-Meteo Marine Weather API"]
    end

    User --> SPA --> Auth
    Auth --> Scoring
    Auth --> Coord
    Coord --> Pipeline
    Coord --> Pref
    Parallel --> ScoreAg --> SafeAg
    ScoreAg --> Scoring
    WxAg --> FS
    TideAg --> FS
    WxAg --> OMF
    WxAg --> OMM
    TideAg --> UKHO
    Coord -.-> AsyncMem --> FS
    SingleContainer --> SM
    ADK --> Obs
```

---

## AgentOps Engineering Matrix (19/19 Criteria)

| Category | Capability | Implementation |
| :--- | :--- | :--- |
| **1. Tool & Interface Design** | Docstrings, Descriptive Naming, Strict Schemas, Guided Errors | 8 verb-noun tools in [`backend/app/agent/tools.py`](backend/app/agent/tools.py) with Google docstrings, Pydantic v2 validation ([`schemas.py`](backend/app/domain/schemas.py)), and `ToolError(error_code, recovery_hint)` |
| **2. Context & Memory** | Constitutional Prompts, Compaction, Persistent Sessions, Async Memory | [`prompts.py`](backend/app/agent/prompts.py), `EventsCompactionConfig` + `ContextCacheConfig` in [`app.py`](backend/app/agent/app.py), custom `FirestoreSessionService` in [`session_service.py`](backend/app/storage/session_service.py), non-blocking [`memory_worker.py`](backend/app/agent/memory_worker.py) |
| **3. Orchestration & Logic** | Multi-Agent Patterns, Strategic Routing, Guardrails, HITL | `ParallelAgent` + `SequentialAgent` ([`subagents.py`](backend/app/agent/subagents.py)), `gemini-3.5-flash-lite` vs `gemini-3.8-flash` routing, `ShouldISailGuardrailPlugin` ([`plugins.py`](backend/app/agent/plugins.py)), ADK `ToolConfirmation` pauses |
| **4. Observability & Tracing** | Structured JSON Logs, Intent vs. Outcome, OTel Tracing, PII Redaction | `structlog` GCP JSON + Ruff `T201` ([`logging.py`](backend/app/observability/logging.py)), paired `agent.tool.intent` / `agent.tool.outcome`, OpenTelemetry Cloud Trace ([`tracing.py`](backend/app/observability/tracing.py)), Cloud DLP + regex/HMAC [`pii_redactor.py`](backend/app/observability/pii_redactor.py) |
| **5. Infrastructure & CI/CD** | Automated Evals, IaC, Secret Management | 10-case golden eval suite ([`backend/tests/evals/`](backend/tests/evals/)), Terraform for Cloud Run/Firestore/Secrets ([`infra/terraform/`](infra/terraform/)), Secret Manager injection + Gitleaks CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) |

---

## Specifications & Documentation

- [`AGENTS.md`](AGENTS.md) — Evergreen repo conventions, commands, and agent boundaries
- [`docs/APP_SPEC.md`](docs/APP_SPEC.md) — Web app, REST/SSE contracts, Firebase Auth, Firestore 24h cache, and scoring engine spec
- [`docs/AGENT_SPEC.md`](docs/AGENT_SPEC.md) — Google ADK multi-agent topology, tool manifests, memory, guardrails, observability, and eval spec
- [`docs/VIDEO_SCRIPT.md`](docs/VIDEO_SCRIPT.md) — Optional 3–4 minute English walkthrough script

---

## Local Development & Verification

```bash
# 1. Configure safe local environment (never commit .env!)
cp .env.example .env

# 2. Backend setup & verification
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ruff check .
mypy app
pytest tests/unit tests/integration tests/evals -v

# 3. Frontend setup, tests & production bundle
cd ../frontend
npm install
npm run typecheck
npm test -- --run
npm run build

# 4. Run full-stack single-container server locally on http://localhost:8080
cd ../backend
uvicorn app.main:app --reload --port 8080
```

### Running Live ADK Evaluations

```bash
cd backend
export GEMINI_API_KEY="<your-key>"
export RUN_LIVE_ADK_EVALS=1
pytest tests/evals/test_agent_evals.py -v
# Or via ADK CLI:
adk eval app/agent tests/evals/golden_sailing.evalset.json --config_file_path tests/evals/test_config.json
```

---

## Deployment on Google Cloud Run & Firebase

### Option A — Single-Container Deployment via Terraform + Secret Manager

```bash
# 1. Build and push the single full-stack container to Artifact Registry
gcloud builds submit --tag europe-west2-docker.pkg.dev/$GCP_PROJECT_ID/should-i-sail/app:v1 .

# 2. Provision Cloud Run, Firestore (with 24h TTL policies), IAM, and Secret Manager shells
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
terraform init
terraform apply

# 3. Populate the ADMIRALTY API key strictly out-of-band in Secret Manager
printf '%s' "$ADMIRALTY_API_KEY" | gcloud secrets versions add admiralty-tidal-api-key --data-file=-

# 4. Deploy owner-scoped Firestore Security Rules
firebase deploy --only firestore:rules,firestore:indexes
```

### Option B — Quick Deploy via ADK CLI or Google Cloud: Antigravity Apps
- **Antigravity Apps:** Connect *Google Cloud: Antigravity Apps* to deploy this single container directly to Cloud Run with a `.cloud.run` HTTPS domain, Cloud Firestore, and Firebase Google Sign-In, then inject `ADMIRALTY_API_KEY` via Cloud Run secret environment variables.
- **ADK CLI (Agent Backend):** `adk deploy cloud_run --project=$GCP_PROJECT_ID --region=europe-west2 --service_name=should-i-sail-agent backend/app/agent`

---

## Data Attribution

- **Weather & Marine Forecasts:** Powered by [Open-Meteo](https://open-meteo.com/) combining UK Met Office (UKMO UK 2 km), ECMWF, DWD, and Météo-France / E.U. Copernicus Marine Service data.
- **UK Tidal Predictions:** Powered by the UK Hydrographic Office [ADMIRALTY UK Tidal API](https://admiraltyapi.portal.azure-api.net/) (Discovery V1).
