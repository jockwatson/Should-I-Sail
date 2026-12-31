"""Strongly-typed Google ADK tool suite for Should-I-Sail.

Every tool adheres to the AgentOps Tool & Interface Design standards:
1. Descriptive verb-noun naming (never vague generic names).
2. Comprehensive Google-style docstrings explaining purpose, parameters, units, and error recovery.
3. Strict Pydantic v2 input/output validation schemas constraining LLM arguments.
4. Guided ``ToolError`` returns giving actionable recovery hints instead of uncaught crashes.
5. Explicit ADK Human-in-the-Loop ``ToolConfirmation`` hooks for high-stakes mutations & safety overrides.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from google.adk.tools.tool_context import ToolContext
from pydantic import BaseModel, Field, ValidationError

from app.agent.memory_worker import compute_local_embedding
from app.clients.admiralty import AdmiraltyApiError
from app.clients.environmental_service import (
    EnvironmentalDataService,
    ForceRefreshCooldownError,
)
from app.clients.open_meteo import OpenMeteoApiError, OpenMeteoClient
from app.domain.schemas import (
    IdealConditions,
    SailingLocation,
    TidePreference,
    ToolError,
    UnitSystem,
    UserProfile,
)
from app.domain.scoring import evaluate_session
from app.domain.units import is_within_uk_bounds, quantize_locale_key
from app.storage.firestore_repo import get_repository, new_id


class _SearchLocalesInput(BaseModel):
    query: str = Field(min_length=2, max_length=100)
    limit: int = Field(default=6, ge=1, le=8)


class _ResolveStationInput(BaseModel):
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    max_distance_km: float = Field(default=30.0, gt=0.0, le=100.0)


class _FetchTidesInput(BaseModel):
    station_id: str = Field(min_length=1, max_length=20)
    duration_days: int = Field(default=7, ge=1, le=7)
    force_refresh: bool = False


class _FetchWeatherMarineInput(BaseModel):
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    is_coastal: bool = True
    force_refresh: bool = False


class _EvaluateSessionInput(BaseModel):
    location_name: str = Field(min_length=2, max_length=100)
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    is_coastal: bool = True
    station_id: str | None = None
    start_iso_utc: str | None = None
    duration_hours: int = Field(default=4, ge=1, le=12)
    unit_system: UnitSystem = UnitSystem.TRADITIONAL


class _PreferencePatchInput(BaseModel):
    unit_system: UnitSystem | None = None
    default_session_hours: int | None = Field(default=None, ge=1, le=12)
    min_wind_kn: float | None = Field(default=None, ge=0.0, le=40.0)
    max_wind_kn: float | None = Field(default=None, ge=2.0, le=50.0)
    hard_max_wind_kn: float | None = Field(default=None, ge=5.0, le=60.0)
    hard_max_gust_kn: float | None = Field(default=None, ge=8.0, le=70.0)
    min_air_temp_c: float | None = Field(default=None, ge=-10.0, le=35.0)
    max_air_temp_c: float | None = Field(default=None, ge=5.0, le=45.0)
    max_wave_height_m: float | None = Field(default=None, ge=0.1, le=6.0)
    tide_preference: TidePreference | None = None
    min_tide_height_m: float | None = Field(default=None, ge=0.0, le=15.0)


def _guided_error(
    error_code: str,
    message: str,
    recovery_hint: str,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return ToolError(
        error_code=error_code,
        message=message,
        recovery_hint=recovery_hint,
        retryable=retryable,
        details=details or {},
    ).model_dump(mode="json")


def _get_uid(tool_context: ToolContext | None) -> str:
    if tool_context is None:
        return "demo-sailor"
    state_uid = tool_context.state.get("user_id")
    if isinstance(state_uid, str) and state_uid.strip():
        return state_uid.strip()
    return "demo-sailor"


async def search_sailing_locales_by_name(
    query: str,
    limit: int = 6,
) -> dict[str, Any]:
    """Search UK coastal and inland sailing venues by place name.

    Combines curated UK sailing venues (e.g. Cowes, Poole Harbour, Plymouth Sound,
    Rutland Water, Grafham Water) with the Open-Meteo Geocoding API filtered strictly
    to Great Britain (countryCode=GB) for V1 UK scope.

    Args:
        query: Place, harbour, bay, or reservoir name to search (2 to 100 characters).
        limit: Maximum number of matching UK venue candidates to return (1 to 8).

    Returns:
        Dictionary with ``status="ok"`` and ``candidates`` list containing ``name``,
        ``region``, ``latitude``, ``longitude``, ``timezone``, and ``estimated_coastal``;
        or a guided ``ToolError`` with ``NO_UK_LOCALE_MATCH`` if no UK match is found.
    """
    try:
        validated = _SearchLocalesInput(query=query, limit=limit)
    except ValidationError as exc:
        return _guided_error(
            "INVALID_SEARCH_QUERY",
            f"Search parameters failed validation: {exc.errors()[0]['msg']}",
            "Ask the sailor for a valid UK town, harbour, bay, or lake name (at least 2 characters).",
        )

    client = OpenMeteoClient()
    candidates = await client.search_uk_locales(validated.query, limit=validated.limit)
    if not candidates:
        return _guided_error(
            "NO_UK_LOCALE_MATCH",
            f"No UK sailing venues matched '{validated.query}'.",
            "Tell the sailor that V1 covers UK coastal and inland venues only, and ask for a nearby UK port, harbour, or reservoir name.",
        )
    return {
        "status": "ok",
        "count": len(candidates),
        "candidates": [c.model_dump(mode="json") for c in candidates],
    }


async def resolve_nearest_uk_tidal_station(
    latitude: float,
    longitude: float,
    max_distance_km: float = 30.0,
) -> dict[str, Any]:
    """Resolve the nearest UKHO ADMIRALTY tidal station within 30 km of UK coordinates.

    Validates that coordinates lie within UK V1 bounds (lat 49.5..61.0, lon -8.6..2.1)
    and computes Haversine distance against the cached catalog of 607 UKHO stations.

    Args:
        latitude: WGS84 latitude in decimal degrees (must lie inside 49.5..61.0 for UK V1).
        longitude: WGS84 longitude in decimal degrees (must lie inside -8.6..2.1 for UK V1).
        max_distance_km: Coastal proximity threshold in kilometres (default 30.0 km).

    Returns:
        Dictionary with ``status="ok"``, ``is_uk_coastal``, and station metadata when coastal,
        or a guided ``ToolError`` with ``LOCATION_OUTSIDE_UK_V1_SCOPE`` or
        ``NO_UK_STATION_WITHIN_RANGE`` (instructing inland non-tidal assessment).
    """
    try:
        validated = _ResolveStationInput(
            latitude=latitude, longitude=longitude, max_distance_km=max_distance_km
        )
    except ValidationError as exc:
        return _guided_error(
            "INVALID_COORDINATES",
            f"Coordinate validation failed: {exc.errors()[0]['msg']}",
            "Request valid WGS84 latitude/longitude coordinates within the UK.",
        )

    if not is_within_uk_bounds(validated.latitude, validated.longitude):
        return _guided_error(
            "LOCATION_OUTSIDE_UK_V1_SCOPE",
            f"Coordinates ({validated.latitude}, {validated.longitude}) are outside UK V1 bounds.",
            "Inform the sailor politely that Should-I-Sail V1 supports UK coastal and inland venues only, and suggest choosing a UK venue.",
        )

    service = EnvironmentalDataService()
    match = await service.resolve_uk_station(
        validated.latitude, validated.longitude, max_distance_km=validated.max_distance_km
    )
    if match is None:
        return _guided_error(
            "NO_UK_STATION_WITHIN_RANGE",
            f"No ADMIRALTY UK tidal station found within {validated.max_distance_km:.0f} km.",
            "Treat this UK location as an INLAND venue (non-tidal lake/reservoir), omit tidal checks cleanly, and proceed with wind and temperature assessment.",
            details={"is_uk_coastal": False},
        )
    station, dist_km = match
    return {
        "status": "ok",
        "is_uk_coastal": True,
        "station_id": station.station_id,
        "station_name": station.name,
        "country": station.country,
        "distance_km": dist_km,
    }


async def fetch_uk_tidal_events_cached(
    station_id: str,
    duration_days: int = 7,
    force_refresh: bool = False,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Retrieve 7-day UKHO ADMIRALTY HighWater/LowWater tidal events using the 24-hour cache.

    Checks Cloud Firestore ``cache_tides/{station_id}`` first to minimize upstream quota
    calls. If ``force_refresh=True``, pauses via ADK Human-in-the-Loop ``ToolConfirmation``
    before bypassing the 24-hour cache.

    Args:
        station_id: Official ADMIRALTY UKHO tidal station ID (e.g., ``'0060'`` for Cowes).
        duration_days: Forecast span in days (1 to 7 inclusive; default 7).
        force_refresh: Bypass the 24-hour cache (requires explicit human confirmation).
        tool_context: ADK runtime tool context injected automatically by Google ADK.

    Returns:
        Dictionary with ``status="ok"``, ``events`` array (HighWater/LowWater in UTC & metres),
        ``cache_hit``, ``fetched_at``, and ``stale_fallback``; or a guided ``ToolError``.
    """
    try:
        validated = _FetchTidesInput(
            station_id=station_id,
            duration_days=duration_days,
            force_refresh=force_refresh,
        )
    except ValidationError as exc:
        return _guided_error(
            "INVALID_TIDAL_REQUEST",
            f"Tidal query arguments invalid: {exc.errors()[0]['msg']}",
            "Provide a non-empty UKHO station_id and duration_days between 1 and 7.",
        )

    if validated.force_refresh and tool_context is not None:
        confirmation = tool_context.tool_confirmation
        if confirmation is None:
            tool_context.request_confirmation(
                hint=(
                    f"Bypass the 24-hour cache and make a live ADMIRALTY API call for station "
                    f"{validated.station_id}? This consumes Discovery API quota."
                ),
                payload={
                    "action_title": "Force Refresh ADMIRALTY Tidal Cache",
                    "risk_level": "medium",
                    "station_id": validated.station_id,
                },
            )
            return {
                "status": "confirmation_required",
                "message": "Awaiting sailor approval to force-refresh the 24-hour tidal cache.",
            }
        if not confirmation.confirmed:
            validated.force_refresh = False

    service = EnvironmentalDataService()
    try:
        res = await service.get_tidal_events(
            station_id=validated.station_id,
            duration_days=validated.duration_days,
            force_refresh=validated.force_refresh,
        )
    except ForceRefreshCooldownError as exc:
        return _guided_error(
            "FORCE_REFRESH_COOLDOWN_ACTIVE",
            str(exc),
            "Inform the sailor the cache was refreshed recently and proceed using the cached tidal predictions.",
        )
    except AdmiraltyApiError as exc:
        return _guided_error(
            exc.error_code,
            exc.message,
            "Proceed with weather and marine assessment, explain that authoritative UKHO tidal predictions are temporarily unavailable, and clearly caution the sailor to consult official UKHO tide tables before launching.",
            retryable=exc.retryable,
        )

    return {
        "status": "ok",
        "station_id": res.station_id,
        "cache_hit": res.cache_hit,
        "stale_fallback": res.stale_fallback,
        "fetched_at": res.fetched_at.isoformat(),
        "event_count": len(res.events),
        "events": [e.model_dump(mode="json") for e in res.events[:16]],
        "notes": res.notes or [],
    }


async def fetch_marine_and_wind_forecast_cached(
    latitude: float,
    longitude: float,
    is_coastal: bool = True,
    force_refresh: bool = False,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Fetch paired Open-Meteo Forecast (UKMO UK 2 km) + Marine Weather via 24-hour locale cache.

    Quantizes coordinates to a ~1.1 km locale bucket (``{lat:.2f}_{lon:.2f}``) in Cloud
    Firestore so nearby sailors share cached 7-day forecasts for 24 hours.

    Args:
        latitude: WGS84 latitude inside UK V1 bounds (49.5..61.0).
        longitude: WGS84 longitude inside UK V1 bounds (-8.6..2.1).
        is_coastal: True to also fetch Open-Meteo Marine wave/swell/SST/current data.
        force_refresh: Bypass 24-hour cache (requires explicit human confirmation).
        tool_context: ADK runtime tool context injected automatically.

    Returns:
        Dictionary with ``status="ok"``, cache metadata, and canonical hourly weather/marine
        summaries (knots, °C, metres, UTC); or a guided ``ToolError``.
    """
    try:
        validated = _FetchWeatherMarineInput(
            latitude=latitude,
            longitude=longitude,
            is_coastal=is_coastal,
            force_refresh=force_refresh,
        )
    except ValidationError as exc:
        return _guided_error(
            "INVALID_FORECAST_REQUEST",
            f"Forecast coordinates invalid: {exc.errors()[0]['msg']}",
            "Request valid UK coordinates inside lat 49.5..61.0 and lon -8.6..2.1.",
        )

    if not is_within_uk_bounds(validated.latitude, validated.longitude):
        return _guided_error(
            "LOCATION_OUTSIDE_UK_V1_SCOPE",
            "Coordinates lie outside the V1 UK coastal and inland geographic scope.",
            "Politely inform the sailor that V1 covers UK sailing venues only.",
        )

    if validated.force_refresh and tool_context is not None:
        confirmation = tool_context.tool_confirmation
        if confirmation is None:
            tool_context.request_confirmation(
                hint="Bypass the 24-hour forecast cache and refresh live Open-Meteo data?",
                payload={
                    "action_title": "Force Refresh 24h Weather Cache",
                    "risk_level": "medium",
                    "locale_key": quantize_locale_key(validated.latitude, validated.longitude),
                },
            )
            return {
                "status": "confirmation_required",
                "message": "Awaiting sailor approval to bypass the 24-hour weather cache.",
            }
        if not confirmation.confirmed:
            validated.force_refresh = False

    service = EnvironmentalDataService()
    try:
        res = await service.get_weather_and_marine(
            latitude=validated.latitude,
            longitude=validated.longitude,
            is_coastal=validated.is_coastal,
            force_refresh=validated.force_refresh,
        )
    except ForceRefreshCooldownError as exc:
        return _guided_error(
            "FORCE_REFRESH_COOLDOWN_ACTIVE",
            str(exc),
            "Proceed using the recently refreshed cached weather data.",
        )
    except OpenMeteoApiError as exc:
        return _guided_error(
            exc.error_code,
            exc.message,
            "Explain that Open-Meteo is temporarily unreachable and suggest retrying in a few minutes.",
            retryable=exc.retryable,
        )

    return {
        "status": "ok",
        "locale_key": quantize_locale_key(validated.latitude, validated.longitude),
        "weather_cache_hit": res.weather_cache_hit,
        "marine_cache_hit": res.marine_cache_hit,
        "is_marine_available": res.is_marine_available,
        "stale_fallback": res.stale_fallback,
        "weather_fetched_at": res.weather_fetched_at.isoformat(),
        "hourly_weather_count": len(res.hourly_weather),
        "hourly_marine_count": len(res.hourly_marine),
        "notes": res.notes or [],
    }


async def evaluate_sailing_session_window(
    location_name: str,
    latitude: float,
    longitude: float,
    is_coastal: bool = True,
    station_id: str | None = None,
    start_iso_utc: str | None = None,
    duration_hours: int = 4,
    unit_system: str = "traditional",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate a multi-hour sailing session against the sailor's ideal conditions.

    Performs all numeric scoring, sinusoidal tidal height interpolation, wind-against-tide
    chop checks, start-to-end deterioration alerts, unit formatting, and 48-hour better-window
    search deterministically in Python so no LLM arithmetic guesswork occurs.

    Args:
        location_name: Human-readable UK venue name (e.g., ``'Cowes (The Solent)'``).
        latitude: Venue WGS84 latitude (49.5..61.0 for UK V1).
        longitude: Venue WGS84 longitude (-8.6..2.1 for UK V1).
        is_coastal: True for coastal venues (includes waves & UKHO tides); False for inland lakes.
        station_id: Optional ADMIRALTY UKHO tidal station ID; auto-resolved if omitted and coastal.
        start_iso_utc: Optional ISO-8601 UTC start timestamp; defaults to current UTC hour.
        duration_hours: Planned session duration in hours (default 4, range 1..12).
        unit_system: Display unit system (``'traditional'``, ``'imperial'``, or ``'metric'``).
        tool_context: ADK runtime tool context injected automatically.

    Returns:
        Dictionary containing ``status="ok"`` and full ``verdict`` (``SessionVerdict`` JSON),
        or a guided ``ToolError`` (e.g. ``WINDOW_OUT_OF_FORECAST_RANGE``).
    """
    try:
        validated = _EvaluateSessionInput(
            location_name=location_name,
            latitude=latitude,
            longitude=longitude,
            is_coastal=is_coastal,
            station_id=station_id,
            start_iso_utc=start_iso_utc,
            duration_hours=duration_hours,
            unit_system=UnitSystem(unit_system.lower()),
        )
    except (ValidationError, ValueError) as exc:
        return _guided_error(
            "INVALID_SESSION_PARAMETERS",
            f"Session evaluation arguments failed validation: {exc}",
            "Ensure duration_hours is 1..12 and unit_system is one of 'traditional', 'imperial', or 'metric'.",
        )

    if not is_within_uk_bounds(validated.latitude, validated.longitude):
        return _guided_error(
            "LOCATION_OUTSIDE_UK_V1_SCOPE",
            f"'{validated.location_name}' is outside UK V1 bounds.",
            "Inform the sailor that V1 covers UK coastal and inland sailing venues only.",
        )

    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    if validated.start_iso_utc:
        try:
            start_dt = datetime.fromisoformat(validated.start_iso_utc.replace("Z", "+00:00"))
            start_dt = start_dt.replace(tzinfo=UTC) if start_dt.tzinfo is None else start_dt.astimezone(UTC)
        except ValueError:
            return _guided_error(
                "INVALID_TIMESTAMP",
                f"Could not parse start_iso_utc='{validated.start_iso_utc}'.",
                "Pass an ISO-8601 UTC timestamp like '2026-07-01T10:00:00Z' or omit start_iso_utc for now.",
            )
    else:
        start_dt = now

    if start_dt > now + timedelta(days=6, hours=12) or start_dt < now - timedelta(hours=2):
        return _guided_error(
            "WINDOW_OUT_OF_FORECAST_RANGE",
            "Requested session start is outside the 7-day forecast & UKHO tidal prediction window.",
            "Tell the sailor that ADMIRALTY UK Tidal Discovery and Open-Meteo provide forecasts for today plus the next 6 days, and ask them to pick a closer date.",
        )

    uid = _get_uid(tool_context)
    repo = get_repository()
    profile = await repo.get_profile(uid)
    conditions = profile.ideal_conditions if profile is not None else IdealConditions()
    overrides = profile.unit_overrides if profile is not None else None

    service = EnvironmentalDataService(repo=repo)
    resolved_station_id = validated.station_id
    resolved_station_name: str | None = None
    station_dist: float | None = None
    effective_coastal = validated.is_coastal

    if effective_coastal and not resolved_station_id:
        match = await service.resolve_uk_station(validated.latitude, validated.longitude)
        if match is not None:
            resolved_station_id = match[0].station_id
            resolved_station_name = match[0].name
            station_dist = match[1]
        else:
            effective_coastal = False

    location = SailingLocation(
        id=f"loc_{quantize_locale_key(validated.latitude, validated.longitude)}",
        name=validated.location_name,
        latitude=validated.latitude,
        longitude=validated.longitude,
        locale_key=quantize_locale_key(validated.latitude, validated.longitude),
        is_coastal=effective_coastal,
        nearest_station_id=resolved_station_id,
        nearest_station_name=resolved_station_name,
        station_distance_km=station_dist,
    )

    try:
        wx, marine, tides, cache_meta = await service.build_location_data(location)
        verdict = evaluate_session(
            location=location,
            conditions=conditions,
            hourly_weather=wx,
            hourly_marine=marine,
            tidal_events=tides,
            start_utc=start_dt,
            duration_hours=validated.duration_hours,
            unit_system=validated.unit_system,
            unit_overrides=overrides,
            cache_metadata=cache_meta,
        )
    except (OpenMeteoApiError, ValueError) as exc:
        return _guided_error(
            "SESSION_EVALUATION_FAILED",
            str(exc),
            "Explain that environmental forecast data for that exact hour was unavailable and suggest trying a slightly earlier or current window.",
            retryable=True,
        )

    verdict_dict = verdict.model_dump(mode="json")
    if tool_context is not None:
        existing = list(tool_context.state.get("last_verdicts") or [])
        existing.append(verdict_dict)
        tool_context.state["last_verdicts"] = existing[-5:]
        tool_context.state["last_safety_flags"] = list(verdict.safety_flags)

    return {
        "status": "ok",
        "cache_hit": cache_meta.weather_cache_hit,
        "verdict": verdict_dict,
    }


async def retrieve_user_sailing_memories(
    query: str,
    top_k: int = 3,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Retrieve relevant PII-scrubbed long-term sailing memories for the authenticated user.

    Performs cosine-similarity vector retrieval over ``users/{uid}/memories`` to surface
    past preferences (boat type, chop tolerance, wetsuit/cold-water notes).

    Args:
        query: Natural-language topic or venue name to search against personal memories.
        top_k: Maximum number of memory notes to return (1 to 5).
        tool_context: ADK runtime tool context injected automatically.

    Returns:
        Dictionary with ``status="ok"`` and ``memories`` list; gracefully returns empty
        list with guidance if no memories are stored yet.
    """
    uid = _get_uid(tool_context)
    clamped_k = max(1, min(top_k, 5))
    try:
        repo = get_repository()
        embedding = compute_local_embedding(query, dims=768)
        records = await repo.search_memories(
            uid=uid, query=query, query_embedding=embedding, top_k=clamped_k
        )
    except Exception as exc:
        return _guided_error(
            "MEMORY_STORE_UNAVAILABLE",
            f"Could not query personal sailing memories: {exc}",
            "Proceed using the sailor's current saved profile thresholds without blocking the assessment.",
            retryable=True,
        )

    return {
        "status": "ok",
        "count": len(records),
        "memories": [
            {"summary": r.summary, "tags": r.tags, "created_at": r.created_at.isoformat()}
            for r in records
        ],
    }


async def update_user_sailing_preferences_confirmed(
    unit_system: str | None = None,
    default_session_hours: int | None = None,
    min_wind_kn: float | None = None,
    max_wind_kn: float | None = None,
    hard_max_wind_kn: float | None = None,
    hard_max_gust_kn: float | None = None,
    min_air_temp_c: float | None = None,
    max_air_temp_c: float | None = None,
    max_wave_height_m: float | None = None,
    tide_preference: str | None = None,
    min_tide_height_m: float | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Update the authenticated sailor's saved thresholds or units WITH Human-in-the-Loop approval.

    Because relaxing wind, gust, wave, or tidal depth limits directly affects safety
    recommendations, this tool enforces an explicit ADK ``ToolConfirmation`` pause before
    persisting any change to Cloud Firestore ``users/{uid}``.

    Args:
        unit_system: Optional new preset (``'traditional'``, ``'imperial'``, or ``'metric'``).
        default_session_hours: Optional default sailing session duration (1..12 hours).
        min_wind_kn: Optional minimum ideal sustained wind in canonical knots.
        max_wind_kn: Optional maximum ideal sustained wind in canonical knots.
        hard_max_wind_kn: Optional hard maximum sustained wind limit in canonical knots.
        hard_max_gust_kn: Optional hard maximum gust limit in canonical knots.
        min_air_temp_c: Optional minimum comfortable air temperature in °C.
        max_air_temp_c: Optional maximum comfortable air temperature in °C.
        max_wave_height_m: Optional maximum comfortable wave height in metres.
        tide_preference: Optional coastal tide preference enum string.
        min_tide_height_m: Optional minimum Chart Datum tide height in metres.
        tool_context: ADK runtime tool context injected automatically.

    Returns:
        Dictionary with ``status="confirmation_required"`` while paused for human approval,
        ``status="ok"`` with updated profile once confirmed, or a guided ``ToolError``.
    """
    try:
        patch = _PreferencePatchInput(
            unit_system=UnitSystem(unit_system.lower()) if unit_system else None,
            default_session_hours=default_session_hours,
            min_wind_kn=min_wind_kn,
            max_wind_kn=max_wind_kn,
            hard_max_wind_kn=hard_max_wind_kn,
            hard_max_gust_kn=hard_max_gust_kn,
            min_air_temp_c=min_air_temp_c,
            max_air_temp_c=max_air_temp_c,
            max_wave_height_m=max_wave_height_m,
            tide_preference=TidePreference(tide_preference.lower()) if tide_preference else None,
            min_tide_height_m=min_tide_height_m,
        )
    except (ValidationError, ValueError) as exc:
        return _guided_error(
            "INVALID_PREFERENCE_UPDATE",
            f"Preference values failed validation: {exc}",
            "Ask the sailor to confirm valid ranges (e.g., session duration 1-12h, min_wind <= max_wind <= hard_max_gust).",
        )

    changes = {k: v for k, v in patch.model_dump(mode="json").items() if v is not None}
    if not changes:
        return _guided_error(
            "EMPTY_PREFERENCE_PATCH",
            "No preference changes were provided.",
            "Ask the sailor which threshold, unit system, or session duration they want to update.",
        )

    uid = _get_uid(tool_context)
    repo = get_repository()
    profile = await repo.get_profile(uid) or UserProfile(uid=uid)

    # Validate merged IdealConditions BEFORE requesting human confirmation
    cond_data = profile.ideal_conditions.model_dump()
    for field_name in (
        "min_wind_kn",
        "max_wind_kn",
        "hard_max_wind_kn",
        "hard_max_gust_kn",
        "min_air_temp_c",
        "max_air_temp_c",
        "max_wave_height_m",
        "tide_preference",
        "min_tide_height_m",
    ):
        val = getattr(patch, field_name)
        if val is not None:
            cond_data[field_name] = val
    try:
        merged_conditions = IdealConditions.model_validate(cond_data)
    except ValidationError as exc:
        return _guided_error(
            "INCONSISTENT_THRESHOLDS",
            f"Proposed limits conflict with existing bounds: {exc.errors()[0]['msg']}",
            "Explain the conflict (for example, max_wind_kn cannot exceed hard_max_wind_kn) and ask the sailor how to adjust both bounds together.",
        )

    # Explicit Human-in-the-Loop confirmation gate via Google ADK ToolConfirmation
    if tool_context is not None:
        confirmation = tool_context.tool_confirmation
        if confirmation is None:
            tool_context.request_confirmation(
                hint=f"Confirm updating your saved sailing profile with: {changes}",
                payload={
                    "action_title": "Confirm Sailing Profile & Safety Limit Update",
                    "risk_level": "high" if any("hard_max" in k for k in changes) else "medium",
                    "proposed_changes": changes,
                },
            )
            return {
                "status": "confirmation_required",
                "proposed_changes": changes,
                "message": "Waiting for explicit sailor approval before saving preference changes.",
            }
        if not confirmation.confirmed:
            return {
                "status": "cancelled_by_user",
                "message": "Sailor declined the update; existing safety thresholds and preferences remain unchanged.",
            }

    updated_profile = profile.model_copy(
        update={
            "unit_system": patch.unit_system or profile.unit_system,
            "default_session_hours": patch.default_session_hours or profile.default_session_hours,
            "ideal_conditions": merged_conditions,
        }
    )
    saved = await repo.save_profile(updated_profile)
    return {
        "status": "ok",
        "message": "Updated sailing profile saved to Cloud Firestore.",
        "profile": saved.model_dump(mode="json"),
    }


async def acknowledge_severe_weather_override_confirmed(
    location_name: str,
    hazards: list[str],
    session_start_utc: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Require explicit Human-in-the-Loop confirmation before advising on a NO_GO hazardous sail.

    Acts as an explicit safety circuit-breaker when gale-force gusts, thunderstorms,
    nightfall, or unsafe drying depths are present during the requested sailing window.

    Args:
        location_name: UK sailing venue where severe hazards were detected.
        hazards: Non-empty list of detected safety hazard descriptions.
        session_start_utc: ISO-8601 UTC start timestamp of the hazardous window.
        tool_context: ADK runtime tool context injected automatically.

    Returns:
        Dictionary with ``status="confirmation_required"`` while waiting for sailor
        acknowledgement, ``status="override_acknowledged"`` if confirmed, or
        ``status="override_declined"`` if cancelled.
    """
    if not hazards:
        return _guided_error(
            "NO_HAZARDS_SPECIFIED",
            "Severe weather override requires at least one explicit hazard description.",
            "Only invoke this tool when evaluate_sailing_session_window reported safety_flags.",
        )

    if tool_context is not None:
        confirmation = tool_context.tool_confirmation
        if confirmation is None:
            tool_context.request_confirmation(
                hint=(
                    f"Severe maritime safety hazards forecast at {location_name} ({session_start_utc}): "
                    f"{'; '.join(hazards)}. Acknowledge these risks before continuing?"
                ),
                payload={
                    "action_title": "Severe Weather Safety Acknowledgement Required",
                    "risk_level": "high",
                    "location_name": location_name,
                    "session_start_utc": session_start_utc,
                    "hazards": hazards,
                    "override_id": f"ovr_{new_id()}",
                },
            )
            return {
                "status": "confirmation_required",
                "message": "Paused pending explicit sailor acknowledgement of forecast safety hazards.",
            }
        if not confirmation.confirmed:
            return {
                "status": "override_declined",
                "message": "Sailor chose not to override the NO_GO safety warning. Recommend postponing or selecting the suggested safer window.",
            }

    return {
        "status": "override_acknowledged",
        "message": (
            f"Sailor explicitly acknowledged hazards at {location_name}. "
            "Provide conservative risk-mitigation advice only and reiterate official UKHO/Met Office checks."
        ),
    }
