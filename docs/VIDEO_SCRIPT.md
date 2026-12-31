# Should-I-Sail — Optional Demo Video Script (3–4 Minutes, English)

> **Security Reminder:** Ensure no real API keys, `.env` files, personal email addresses, or private/internal URLs appear on screen during recording. Use synthetic demo profiles (*Cowes, Isle of Wight* and *Rutland Water*).

## 1. Problem & Objective (0:00 – 0:45)
- **Hook:** Checking whether it is good to go sailing in the UK normally means juggling wind apps, marine wave models, and UKHO tide tables—and mentally calculating whether a gentle morning breeze will turn into gale gusts or choppy wind-over-tide two hours into a 4-hour sail.
- **Solution:** Introduce **Should-I-Sail**, a UK coastal & inland agentic sailing advisor built with Google ADK, Gemini 3.x, FastAPI, React, Firebase Authentication, and Cloud Firestore on a single Google Cloud Run container.

## 2. Architecture & AgentOps Walkthrough (0:45 – 2:00)
- Show the architecture diagram in `README.md`:
  - **Multi-Agent Orchestration (`backend/app/agent/`):** Root `SailingCoordinatorAgent` delegating to a `ParallelAgent` (`WeatherMarineAgent` + `TidalAnalysisAgent`), feeding a `SequentialAgent` (`SessionScoringAgent` -> `SafetyVerifierAgent`), plus `PreferenceManagerAgent`.
  - **Strategic Model Routing:** Fast routing/tool/compaction on `gemini-3.5-flash-lite`; complex 4-hour temporal synthesis and safety verification on `gemini-3.8-flash`.
  - **24-Hour Shared Locale Cache:** ADMIRALTY UK Tidal API (607 stations) + paired Open-Meteo Forecast (UKMO UK 2 km) and Marine Weather APIs cached for 24 hours in Cloud Firestore.
  - **AgentOps Engineering:** Strict Pydantic schemas + guided error hints, `FirestoreSessionService` + `EventsCompactionConfig` + async memory consolidation, `ShouldISailGuardrailPlugin` (prompt-injection check, loop cap, intent-vs-outcome JSON logging, OpenTelemetry tracing, PII redaction), and Terraform IaC + Secret Manager.

## 3. Live Application Demo (2:00 – 3:15)
1. Sign in via Google Sign-In (or Demo Mode) on the Cloud Run URL.
2. Show Dashboard cards for **Cowes (Coastal UK)** and **Rutland Water (Inland UK)**—highlight how Rutland Water cleanly skips tidal scoring while Cowes includes UKHO High/Low Water and wave height.
3. Click the **Unit Switcher** (`Traditional kn/°C` -> `Imperial mph/°F` -> `Metric km/h/°C`) to show instant lossless conversion with zero extra API calls.
4. Expand the **4-Hour Session Timeline Chart** showing how wind, gusts, temperature, and tide evolve hour-by-hour.
5. Open **Skipper AI Chat**, ask *"Should I sail at Cowes for 4 hours this afternoon, and raise my max gust limit to 28 knots?"*—demonstrate the **Human-in-the-Loop Confirmation Card** pausing before mutating safety thresholds.

## 4. Automated Evaluation & CI Proof (3:15 – 3:45)
- Show `pytest` + ADK golden eval suite passing in terminal / GitHub Actions CI (`ruff`, `mypy`, unit/integration/evals, secret scan, `terraform validate`), plus structured JSON intent/outcome logs with redacted PII.
