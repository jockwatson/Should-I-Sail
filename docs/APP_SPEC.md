# Application & Feature Specification (`APP_SPEC.md`)

> **Scope:** Web application, REST/SSE APIs, Firebase Auth, Cloud Firestore data model, UK V1 geographic rules, deterministic 4-hour sailing scoring engine, unit conversions, and 24-hour upstream caching.
> **Companion Doc:** See `docs/AGENT_SPEC.md` for Google ADK multi-agent design, tool manifests, memory lifecycle, guardrails, observability, and evaluation suites.

---

## 1. Done When (App Verification Gates)

- [ ] **Auth & Isolation:** Unauthenticated requests to `/api/v1/profile`, `/api/v1/locations`, `/api/v1/assess`, and `/api/v1/chat` return HTTP `401` with `{"error": {"code": "UNAUTHORIZED", "message": "..."}}`. Cross-user access attempts return HTTP `403`/`404` and are blocked by `infra/firestore.rules`.
- [ ] **UK V1 Geographic Scope:** Requests outside `lat 49.5..61.0` or `lon -8.6..2.1` return HTTP `422` (`LOCATION_OUTSIDE_UK_V1_SCOPE`).
- [ ] **Coastal vs. Inland Classification:** UK locations within `30 km` of one of the 607 ADMIRALTY UK tidal stations (and not flagged inland) bind to that `stationId` and evaluate wind + temp + waves + tides; UK inland venues omit tide/wave scoring cleanly without error.
- [ ] **4-Hour Session Evolution:** Assessing a location over `[start_time, start_time + duration_hours]` (default `4h`, range `1–12h`) scores every hour and explicitly calls out mid-session deterioration (e.g., gusts exceeding limit at `T+3h`, wind-against-tide chop, temperature drop, or drying depth).
- [ ] **Lossless Unit Switching:** Switching between `traditional` (`kn`, `°C`, `m`, `nm`), `imperial` (`mph`, `°F`, `ft`, `mi`), and `metric` (`km/h`, `°C`, `m`, `km`) updates all values deterministically (`±0.1`) with `0` upstream API calls.
- [ ] **24-Hour Shared Locale Cache:** Repeat queries for the same quantized locale (`{lat:.2f}_{lon:.2f}`) or nearest ADMIRALTY `stationId` within 24 hours serve from Firestore (`cache_hit: true`, `0` upstream HTTP calls).

---

## 2. Architecture & Deployment Target

- **Runtime:** Single Google Cloud Run container running Python 3.12 + FastAPI (`uvicorn` on `$PORT`, default `8080`). FastAPI serves `/api/v1/*` and mounts the compiled React + Vite SPA (`frontend/dist`) at `/`.
- **Auth:** Firebase Authentication (Google Sign-In primary; verified server-side with `firebase-admin`). Supports an optional read-only Demo Mode on the frontend backed by synthetic UK sample fixtures when unauthenticated.
- **Database & Cache:** Cloud Firestore (Native Mode) with owner-scoped security rules (`infra/firestore.rules`) and TTL auto-expiration on `expiresAt`.

---

## 3. REST & SSE API Contracts

All endpoints under `/api/v1/*` require `Authorization: Bearer <firebase-id-token>` unless explicitly noted (`GET /api/v1/health`, `GET /api/v1/demo/assess`).

| Method & Path | Purpose | Request / Query | Response (`200 OK`) |
| :--- | :--- | :--- | :--- |
| `GET /api/v1/health` | Cloud Run liveness/readiness probe | None | `{"status": "ok", "version": "1.0.0", "storage": "firestore\|memory"}` |
| `GET /api/v1/profile` | Fetch or auto-initialize authenticated user profile | None | `UserProfile` (unit preset, overrides, ideal thresholds, `default_session_hours`) |
| `PUT /api/v1/profile` | Update unit preferences, default session hours, and ideal conditions | `UserProfileUpdate` | Updated `UserProfile` |
| `GET /api/v1/locations` | List authenticated user's favourite UK sailing locations | None | `list[SailingLocation]` |
| `GET /api/v1/locations/search` | Search UK venues via Open-Meteo Geocoding (`countryCode=GB`) + curated UK quick-picks | `?q=<query>&limit=8` | `list[LocaleSearchResult]` |
| `POST /api/v1/locations` | Save a favourite UK sailing location (auto-resolves nearest ADMIRALTY station) | `SailingLocationCreate` | `201 Created` -> `SailingLocation` |
| `DELETE /api/v1/locations/{id}` | Remove a saved favourite location owned by caller | Path `id` | `204 No Content` |
| `POST /api/v1/assess` | Deterministic session assessment for one or all saved locations | `{ location_ids?, start_iso_utc?, duration_hours=4, unit_system? }` | `AssessmentBatchResponse` (`verdicts[]`, `cache_summary`) |
| `GET /api/v1/demo/assess` | Public read-only demo assessment (*Cowes* coastal + *Rutland Water* inland) | `?unit_system=traditional&duration_hours=4` | `AssessmentBatchResponse` (synthetic UK demo data) |
| `POST /api/v1/chat` | Invoke Google ADK multi-agent sailing advisor (JSON or SSE stream) | `{ session_id?, message, location_id?, unit_system? }` | `AgentChatResponse` (reply, structured `verdict?`, `pending_confirmation?`, `trace_id`) |
| `POST /api/v1/chat/confirm` | Submit Human-in-the-Loop approval/rejection for a paused ADK tool call | `{ session_id, confirmation_id, approved: bool, payload? }` | Resumed `AgentChatResponse` |

---

## 4. Firestore Collections & 24-Hour Cache Contract

| Collection Path | Access | Key Fields | TTL / Retention |
| :--- | :--- | :--- | :--- |
| `users/{uid}` | Owner R/W | `unit_system`, `unit_overrides`, `default_session_hours`, `ideal_conditions`, `updated_at` | Persistent |
| `users/{uid}/locations/{locId}` | Owner R/W | `name`, `lat`, `lon`, `locale_key`, `is_coastal`, `nearest_station_id`, `nearest_station_name`, `station_distance_km` | Persistent |
| `users/{uid}/memories/{memId}` | Server R/W (owner-scoped) | `summary` (PII-scrubbed), `tags`, `embedding` (Vector 768), `created_at` | Persistent |
| `agent_sessions/{sessionId}` | Server only | `app_name`, `user_id`, `state`, `last_update_time` (+ `events` subcollection) | 30-day rolling |
| `tidal_stations/{stationId}` | Server only | ADMIRALTY UKHO station ID, name, country, lat/lon (`607` UK stations) | 30-day refresh |
| `cache_tides/{stationId}` | Server only | `events: ITidalEvent[]` (7 days), `fetched_at`, `expires_at` (`+24h`), `last_force_refresh_at` | **24h TTL** (`expires_at`) |
| `cache_weather/{localeKey}` | Server only | 7-day hourly/daily Open-Meteo Forecast (`localeKey = "{lat:.2f}_{lon:.2f}"`), `fetched_at`, `expires_at` | **24h TTL** (`expires_at`) |
| `cache_marine/{localeKey}` | Server only | 7-day hourly Open-Meteo Marine (`is_marine_available`, waves, SST, currents), `fetched_at`, `expires_at` | **24h TTL** (`expires_at`) |

---

## 5. External Data Sources & Scoring Engine

### 5.1 ADMIRALTY UK Tidal API (V1 Discovery)
- **Base URL:** `https://admiraltyapi.azure-api.net/uktidalapi`
- **Auth Header:** `Ocp-Apim-Subscription-Key` injected exclusively from Secret Manager / env var `ADMIRALTY_API_KEY`.
- **Endpoints:** `GET /api/V1/Stations` (607 UK stations, cached 30d) and `GET /api/V1/Stations/{stationId}/TidalEvents?duration=7` (HighWater/LowWater events in UTC and metres above Chart Datum, cached 24h).
- **Tidal Interpolation:** Sinusoidal / Rule-of-Twelfths interpolation between bracketing High/Low Water events yields hourly height (`m`), tidal state (`rising_flood`, `falling_ebb`, `slack_high`, `slack_low`), and height change rate (`m/hr`).
- **Wind-Against-Tide Heuristic:** Flags elevated steep-chop risk when sustained wind >= `14 kn` opposes strong tidal stream / mid-tide flow (hours 2–5 of tide cycle) or ocean current direction within `±45°` of reciprocal (`180°`).

### 5.2 Open-Meteo Paired APIs (UKMO UK 2 km + Marine + Geocoding)
- **Forecast API (`https://api.open-meteo.com/v1/forecast`):** `temperature_2m`, `apparent_temperature`, `wind_speed_10m`, `wind_gusts_10m`, `wind_direction_10m`, `precipitation`, `precipitation_probability`, `weather_code`, `visibility`, `pressure_msl`, `is_day`, daily `sunrise`, `sunset` (`wind_speed_unit=kn`, `temperature_unit=celsius`, `timezone=UTC`, `forecast_days=7`).
- **Marine Weather API (`https://marine-api.open-meteo.com/v1/marine`):** `wave_height`, `wave_direction`, `wave_period`, `swell_wave_height`, `swell_wave_period`, `sea_surface_temperature`, `ocean_current_velocity`, `ocean_current_direction`, `sea_level_height_msl` (`cell_selection=sea`, `length_unit=metric`, `timezone=UTC`, `forecast_days=7`).
- **Geocoding API (`https://geocoding-api.open-meteo.com/v1/search`):** `countryCode=GB`, `language=en`, `count=8`.

### 5.3 Canonical Unit Conversions
- `mph = kn * 1.15078` | `km/h = kn * 1.852` | `m/s = kn * 0.514444`
- `°F = (°C * 9 / 5) + 32`
- `ft = m * 3.28084`
- `nm = km / 1.852` | `mi = km * 0.621371`
- Beaufort scale (`F0`–`F12`) derived from knots thresholds (`<1, 1–3, 4–6, 7–10, 11–16, 17–21, 22–27, 28–33, 34–40, 41–47, 48–55, 56–63, >=64`).

---

## 6. UI Views & States

1. **Auth / Demo Landing:** One-click Google Sign-In + instant "Explore UK Demo" preview.
2. **Dashboard:** Favourite UK locations grid showing Verdict (`GO` / `MARGINAL` / `NO_GO`), Score (`0–100`), Coastal/Inland badge, start->end metric pills, Evolution Alerts, and 24h Cache Freshness badge; expandable **4-Hour Session Timeline** (Recharts wind/gusts/temp/tide curve).
3. **Top Controls:** Instant `Traditional | Imperial | Metric` switcher + Session start time & duration selector (`2h / 4h / 6h / 8h`).
4. **Locations & Ideal Conditions Modal/Page:** UK venue search + curated UK quick-picks + sliders for wind, gusts, temp, wave height, and coastal tide preferences.
5. **Skipper AI Chat Drawer:** Conversational multi-agent interface with starter prompts and inline **Human-in-the-Loop Confirmation Cards** (`Approve` / `Cancel`).
6. **Attribution & Safety Footer:** Open-Meteo (UKMO/ECMWF/DWD/Copernicus Marine) + UKHO ADMIRALTY attribution and *"Advisory only — not for primary coastal navigation"* disclaimer.
