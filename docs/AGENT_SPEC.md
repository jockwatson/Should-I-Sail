# Agent-System Specification (`AGENT_SPEC.md`)

> **Scope:** Google ADK multi-agent orchestration, strategic model routing, tool manifests & guided errors, constitutional system prompts, Firestore session persistence, history compaction, async memory consolidation, policy guardrails, HITL confirmations, OpenTelemetry tracing, structured intent-vs-outcome logging, PII redaction, and automated evaluation suites.
> **Target:** 95 / 95 points on the *AI in 5 Days Assessment Agent* AgentOps Code Review Matrix.

---

## 1. Done When (Agent Verification Gates)

- [ ] **Multi-Agent Pattern:** Root `SailingCoordinatorAgent` delegates condition checks to `SailingAssessmentPipeline` (`SequentialAgent` wrapping `EnvironmentalDataGatherer` [`ParallelAgent`] -> `SessionScoringAgent` -> `SafetyVerifierAgent`) and profile edits to `PreferenceManagerAgent`.
- [ ] **Strategic Model Routing:** Fast routing/tool/compaction agents use `MODEL_FAST` (`gemini-3.5-flash-lite`); temporal synthesis and safety critique use `MODEL_REASONING` (`gemini-3.8-flash`).
- [ ] **Strict Tool Contracts:** All 8 ADK tools have Google-style docstrings, descriptive verb-noun names, Pydantic v2 schemas, and structured `ToolError(error_code, message, recovery_hint, retryable)` returns.
- [ ] **Context & Memory:** ADK `App` uses `EventsCompactionConfig` (`LlmEventSummarizer`) + `ContextCacheConfig`, persists turns in `FirestoreSessionService(BaseSessionService)`, and runs post-turn memory consolidation asynchronously without blocking responses.
- [ ] **Guardrails & HITL:** `ShouldISailGuardrailPlugin` enforces prompt-injection blocking, `uid` isolation, loop/tool caps (`max_tool_calls=8`, `max_llm_calls=6`), paired `agent.tool.intent`/`agent.tool.outcome` logging, and ADK `ToolConfirmation` pauses on profile mutations, severe-weather overrides, and forced cache refreshes.
- [ ] **Observability & Privacy:** Zero bare `print()` calls, `structlog` JSON logs correlated with OpenTelemetry trace/span IDs, and `PIIRedactor` (Cloud DLP + regex/HMAC fallback) active on all logs, traces, and memories.
- [ ] **Automated Evals:** `backend/tests/evals/golden_sailing.evalset.json` passes `pytest` / `adk eval` in CI with `tool_trajectory_avg_score >= 0.90`.

---

## 2. Multi-Agent Topology & Model Routing

| Agent | ADK Type | Model Tier (Env Default) | Responsibility |
| :--- | :--- | :--- | :--- |
| `SailingCoordinatorAgent` | `LlmAgent` (root) | `MODEL_FAST` (`gemini-3.5-flash-lite`) | Triage user query, retrieve sailing memories, route to assessment pipeline or preference manager |
| `EnvironmentalDataGatherer` | `ParallelAgent` | Container | Runs `WeatherMarineAgent` and `TidalAnalysisAgent` concurrently |
| `WeatherMarineAgent` | `LlmAgent` | `MODEL_FAST` (`gemini-3.5-flash-lite`) | Invokes `fetch_marine_and_wind_forecast_cached` for the target UK locale |
| `TidalAnalysisAgent` | `LlmAgent` | `MODEL_FAST` (`gemini-3.5-flash-lite`) | Invokes `resolve_nearest_uk_tidal_station` and `fetch_uk_tidal_events_cached` (or marks inland) |
| `SailingAssessmentPipeline` | `SequentialAgent` | Container | Runs `EnvironmentalDataGatherer` -> `SessionScoringAgent` -> `SafetyVerifierAgent` |
| `SessionScoringAgent` | `LlmAgent` | `MODEL_REASONING` (`gemini-3.8-flash`) | Calls `evaluate_sailing_session_window` and synthesizes 4-hour evolution narrative in user's units |
| `SafetyVerifierAgent` | `LlmAgent` | `MODEL_REASONING` (`gemini-3.8-flash`) | Self-eval critique: checks numeric grounding, safety disclaimers, triggers HITL on severe `NO_GO` override |
| `PreferenceManagerAgent` | `LlmAgent` | `MODEL_FAST` (`gemini-3.5-flash-lite`) | Searches UK venues and edits preferences/locations with mandatory HITL `ToolConfirmation` |

---

## 3. Tool Manifest (`backend/app/agent/tools.py`)

1. `search_sailing_locales_by_name`: Search UK coastal/inland sailing venues (`countryCode=GB`). Guided errors: `LOCATION_OUTSIDE_UK_V1_SCOPE`, `NO_UK_LOCALE_MATCH`.
2. `resolve_nearest_uk_tidal_station`: Find nearest ADMIRALTY station within `30 km` via Haversine distance over cached 607-station catalog. Guided errors: `LOCATION_OUTSIDE_UK_V1_SCOPE`, `NO_UK_STATION_WITHIN_RANGE` (inland guidance).
3. `fetch_uk_tidal_events_cached`: Retrieve 7-day ADMIRALTY High/Low Water events with 24h Firestore cache (and `<48h` stale fallback). Guided errors: `ADMIRALTY_API_UNAVAILABLE`, `FORCE_REFRESH_COOLDOWN_ACTIVE`.
4. `fetch_marine_and_wind_forecast_cached`: Retrieve paired Open-Meteo Forecast (UKMO UK 2 km) + Marine (if coastal) 7-day hourly data with 24h Firestore cache. Guided errors: `MARINE_GRID_UNAVAILABLE` (inland guidance), `OPEN_METEO_UNAVAILABLE`.
5. `evaluate_sailing_session_window`: Deterministic scoring across `[start_iso_utc, start + duration_hours]` returning `SessionVerdict` (`GO` / `MARGINAL` / `NO_GO`), hourly timeline, evolution alerts, wind-over-tide risk, alternative better window, and formatted unit values. Guided error: `WINDOW_OUT_OF_FORECAST_RANGE`.
6. `retrieve_user_sailing_memories`: Semantic search over owner-scoped PII-redacted sailing memories in Firestore. Guided error: `MEMORY_STORE_UNAVAILABLE`.
7. `update_user_sailing_preferences_confirmed` (**HITL**): Modifies saved thresholds, unit preset, default session hours, or locations ONLY after `tool_context.request_confirmation(...)` is approved.
8. `acknowledge_severe_weather_override_confirmed` (**HITL**): Explicit safety stop requiring human confirmation before providing detailed planning guidance when severe `NO_GO` hazards (gale gusts >=28 kn, thunderstorms, nightfall, drying depth) are present.

---

## 4. Context, Compaction & Async Memory Lifecycle

- **Constitutional Prompts (`backend/app/agent/prompts.py`):** Define persona, UK maritime physics, strict grounding (zero fabricated metrics), unit discipline, and mandatory *"Not for primary navigation"* reminder.
- **History Compaction (`backend/app/agent/app.py`):** `App(..., events_compaction_config=EventsCompactionConfig(compaction_interval=4, overlap_size=1, summarizer=LlmEventSummarizer(llm=...)), context_cache_config=ContextCacheConfig(...))`.
- **Persistent Sessions (`backend/app/storage/session_service.py`):** `FirestoreSessionService(BaseSessionService)` persists `Session` objects, scoped state, and chronological events to Cloud Firestore (`agent_sessions/{sessionId}/events`), with an in-memory fallback for isolated offline unit tests.
- **Async Memory Consolidation (`backend/app/agent/memory_worker.py`):** Dispatched non-blocking via `asyncio.create_task` in `after_agent_callback` to distill user sailing preferences/feedback, scrub PII via `PIIRedactor`, embed, and upsert to `users/{uid}/memories`.

---

## 5. Guardrails, Observability & Privacy

- **Policy Plugin (`backend/app/agent/plugins.py`):**
  - `before_model_callback`: Prompt-injection filter, LLM step cap (`<= 6`), injects verified `uid` and `unit_system`.
  - `before_tool_callback`: Verifies `uid` scope, tool-call loop cap (`<= 8`), UK bounds validation, logs structured `agent.tool.intent`.
  - `after_tool_callback`: Logs structured `agent.tool.outcome` (latency, `cache_hit`, `outcome_matches_intent`), converts unhandled exceptions into guided `ToolError`.
  - `after_model_callback`: Self-eval safety verification ensuring `NO_GO` advisories carry explicit hazard warnings and timestamps.
- **Tracing (`backend/app/observability/tracing.py`):** OpenTelemetry `TracerProvider` instrumenting FastAPI, `httpx`, and ADK agent/tool spans, exporting to Google Cloud Trace (`ENABLE_CLOUD_TRACE=true`) or console/OTLP locally.
- **PII Redaction (`backend/app/observability/pii_redactor.py`):** Deterministic scrubbing (emails, phones, tokens, `Ocp-Apim-Subscription-Key`, HMAC-hashed UIDs) + optional Google Cloud DLP (`ENABLE_CLOUD_DLP=true`).

---

## 6. Evaluation Harness (`backend/tests/evals/`)

- **Golden Dataset (`golden_sailing.evalset.json`):** 10+ deterministic scenarios covering UK coastal `GO`, 4-hour wind deterioration (`MARGINAL`/`NO_GO`), wind-against-tide hazard, UK inland lake (*Rutland Water*), out-of-UK rejection (`LOCATION_OUTSIDE_UK_V1_SCOPE`), unit switching (`traditional`/`imperial`/`metric`), multi-location comparison, HITL preference confirmation, severe weather override confirmation, and prompt-injection refusal.
- **Metrics (`test_config.json`):** `tool_trajectory_avg_score >= 0.90`, `response_match_score >= 0.80`, zero hallucinated numeric assertions, and zero PII leaks.
