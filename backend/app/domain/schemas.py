"""Strict Pydantic v2 schemas for Should-I-Sail domain, REST APIs, and ADK tools.

All persisted thresholds and weather/marine/tidal payloads use canonical internal units:
- Wind, gusts, and ocean current speeds: knots (kn)
- Air, apparent, and sea surface temperatures: degrees Celsius (°C)
- Wave, swell, and tidal heights: metres (m)
- Distances and visibility: kilometres (km)
- Timestamps: ISO-8601 UTC strings
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class UnitSystem(StrEnum):
    """Supported high-level sailing unit presets."""

    TRADITIONAL = "traditional"
    IMPERIAL = "imperial"
    METRIC = "metric"


class WindUnit(StrEnum):
    """Supported wind and current speed units."""

    KN = "kn"
    MPH = "mph"
    KMH = "kmh"
    MS = "ms"


class TempUnit(StrEnum):
    """Supported temperature units."""

    C = "c"
    F = "f"


class HeightUnit(StrEnum):
    """Supported wave and tidal height units."""

    M = "m"
    FT = "ft"


class DistanceUnit(StrEnum):
    """Supported distance and visibility units."""

    NM = "nm"
    MI = "mi"
    KM = "km"


class UnitOverrides(BaseModel):
    """Optional granular unit overrides on top of a UnitSystem preset."""

    wind: WindUnit | None = Field(default=None, description="Override wind/gust speed unit.")
    temperature: TempUnit | None = Field(default=None, description="Override air/sea temperature unit.")
    height: HeightUnit | None = Field(default=None, description="Override wave/tide height unit.")
    distance: DistanceUnit | None = Field(default=None, description="Override distance/visibility unit.")


class TidePreference(StrEnum):
    """Preferred tidal phase for coastal sailing venues."""

    ANY = "any"
    RISING_FLOOD = "rising_flood"
    FALLING_EBB = "falling_ebb"
    AROUND_HIGH_WATER = "around_high_water"
    AVOID_LOW_WATER = "avoid_low_water"


class TidalState(StrEnum):
    """Interpolated tidal phase at a given hour."""

    RISING_FLOOD = "rising_flood"
    FALLING_EBB = "falling_ebb"
    SLACK_HIGH = "slack_high"
    SLACK_LOW = "slack_low"
    UNKNOWN = "unknown"


class VerdictLevel(StrEnum):
    """Overall sailing suitability classification."""

    GO = "GO"
    MARGINAL = "MARGINAL"
    NO_GO = "NO_GO"


class AlertSeverity(StrEnum):
    """Severity level for session evolution alerts."""

    INFO = "info"
    WARNING = "warning"
    HAZARD = "hazard"


class IdealConditions(BaseModel):
    """Sailor's preferred and hard-limit sailing thresholds stored in canonical units."""

    min_wind_kn: float = Field(
        default=6.0, ge=0.0, le=40.0, description="Minimum ideal sustained wind in knots."
    )
    max_wind_kn: float = Field(
        default=18.0, ge=2.0, le=50.0, description="Maximum ideal sustained wind in knots."
    )
    hard_max_wind_kn: float = Field(
        default=22.0, ge=5.0, le=60.0, description="Hard upper sustained wind limit (NO_GO above) in knots."
    )
    hard_max_gust_kn: float = Field(
        default=26.0, ge=8.0, le=70.0, description="Hard upper wind gust limit (NO_GO above) in knots."
    )
    avoid_wind_directions: list[str] = Field(
        default_factory=list,
        description="Optional compass sectors to avoid (e.g., ['N', 'NNE'] for offshore gusts).",
    )
    min_air_temp_c: float = Field(
        default=10.0, ge=-10.0, le=35.0, description="Minimum comfortable air temperature in °C."
    )
    max_air_temp_c: float = Field(
        default=30.0, ge=5.0, le=45.0, description="Maximum comfortable air temperature in °C."
    )
    use_apparent_temp: bool = Field(
        default=True, description="Whether to evaluate feels-like (apparent) temperature alongside air temp."
    )
    min_sea_temp_c: float = Field(
        default=9.0, ge=0.0, le=30.0, description="Minimum comfortable sea surface temperature in °C (coastal)."
    )
    max_wave_height_m: float = Field(
        default=1.2, ge=0.1, le=6.0, description="Maximum comfortable significant wave height in metres (coastal)."
    )
    max_swell_height_m: float = Field(
        default=1.5, ge=0.1, le=8.0, description="Maximum comfortable swell wave height in metres (coastal)."
    )
    tide_preference: TidePreference = Field(
        default=TidePreference.ANY, description="Preferred tidal state for coastal venues."
    )
    min_tide_height_m: float | None = Field(
        default=None,
        ge=0.0,
        le=15.0,
        description="Optional minimum tide height above Chart Datum in metres (e.g., drying slipways).",
    )
    warn_wind_against_tide: bool = Field(
        default=True, description="Flag steep chop risk when strong wind opposes tidal flow."
    )

    @model_validator(mode="after")
    def validate_ranges(self) -> IdealConditions:
        """Ensure min <= max <= hard_max bounds remain logically consistent."""
        if self.min_wind_kn > self.max_wind_kn:
            raise ValueError("min_wind_kn must be <= max_wind_kn")
        if self.max_wind_kn > self.hard_max_wind_kn:
            raise ValueError("max_wind_kn must be <= hard_max_wind_kn")
        if self.hard_max_wind_kn > self.hard_max_gust_kn:
            raise ValueError("hard_max_wind_kn must be <= hard_max_gust_kn")
        if self.min_air_temp_c >= self.max_air_temp_c:
            raise ValueError("min_air_temp_c must be < max_air_temp_c")
        return self


class UserProfile(BaseModel):
    """Authenticated sailor profile persisted in Cloud Firestore."""

    uid: str = Field(description="Authenticated Firebase user UID.")
    display_name: str = Field(default="Sailor", description="Display name shown in UI only.")
    unit_system: UnitSystem = Field(default=UnitSystem.TRADITIONAL)
    unit_overrides: UnitOverrides = Field(default_factory=UnitOverrides)
    default_session_hours: int = Field(
        default=4, ge=1, le=12, description="Default sailing session duration in hours."
    )
    ideal_conditions: IdealConditions = Field(default_factory=IdealConditions)
    updated_at: datetime | None = None


class UserProfileUpdate(BaseModel):
    """Partial update payload for user profile settings."""

    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    unit_system: UnitSystem | None = None
    unit_overrides: UnitOverrides | None = None
    default_session_hours: int | None = Field(default=None, ge=1, le=12)
    ideal_conditions: IdealConditions | None = None


class TidalStationInfo(BaseModel):
    """Authoritative UKHO ADMIRALTY tidal station metadata."""

    station_id: str = Field(description="ADMIRALTY Tidal Station Number (e.g., '0060').")
    name: str = Field(description="Official station name.")
    country: str = Field(default="United Kingdom")
    latitude: float = Field(ge=49.0, le=62.0)
    longitude: float = Field(ge=-9.5, le=3.0)
    continuous_heights_available: bool = False
    footnote: str | None = None


class SailingLocation(BaseModel):
    """User's saved UK coastal or inland sailing venue."""

    id: str = Field(description="Stable unique ID for this saved location.")
    name: str = Field(min_length=2, max_length=100)
    latitude: float = Field(ge=49.5, le=61.0, description="WGS84 latitude inside UK V1 bounds.")
    longitude: float = Field(ge=-8.6, le=2.1, description="WGS84 longitude inside UK V1 bounds.")
    locale_key: str = Field(description="Quantized 2-decimal coordinate cache key (e.g., '50.76_-1.30').")
    timezone: str = Field(default="Europe/London")
    is_coastal: bool = Field(description="True for UK coastal venues; False for inland lakes/reservoirs.")
    nearest_station_id: str | None = Field(default=None, description="Nearest ADMIRALTY UK station ID if coastal.")
    nearest_station_name: str | None = None
    station_distance_km: float | None = Field(default=None, ge=0.0)
    custom_conditions: IdealConditions | None = Field(
        default=None, description="Optional per-location ideal conditions override."
    )


class SailingLocationCreate(BaseModel):
    """Request model to save a new UK favourite sailing location."""

    name: str = Field(min_length=2, max_length=100)
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    is_coastal: bool | None = Field(
        default=None,
        description="Optional manual coastal/inland override; auto-detected when omitted.",
    )
    timezone: str = Field(default="Europe/London")
    custom_conditions: IdealConditions | None = None


class LocaleSearchResult(BaseModel):
    """Candidate UK sailing venue returned by Open-Meteo Geocoding or curated quick-picks."""

    name: str
    region: str = ""
    country_code: str = "GB"
    latitude: float
    longitude: float
    timezone: str = "Europe/London"
    estimated_coastal: bool = True
    curated: bool = False


class TidalEvent(BaseModel):
    """Single HighWater or LowWater prediction from ADMIRALTY UK Tidal API."""

    event_type: Literal["HighWater", "LowWater"]
    date_time: datetime
    height_m: float | None = Field(default=None, description="Tidal height in metres above Chart Datum.")
    is_approximate_time: bool = False
    is_approximate_height: bool = False
    filtered: bool = False


class HourlyWeatherPoint(BaseModel):
    """Canonical hourly meteorological forecast point (Open-Meteo UKMO UK 2 km / Forecast API)."""

    time_utc: datetime
    temperature_2m_c: float
    apparent_temperature_c: float
    wind_speed_10m_kn: float
    wind_gusts_10m_kn: float
    wind_direction_10m_deg: float
    precipitation_mm: float = 0.0
    precipitation_probability_pct: float = 0.0
    weather_code: int = 0
    visibility_km: float = 20.0
    pressure_msl_hpa: float = 1013.0
    is_day: bool = True


class HourlyMarinePoint(BaseModel):
    """Canonical hourly marine forecast point (Open-Meteo Marine Weather API)."""

    time_utc: datetime
    wave_height_m: float | None = None
    wave_direction_deg: float | None = None
    wave_period_s: float | None = None
    swell_wave_height_m: float | None = None
    swell_wave_period_s: float | None = None
    sea_surface_temperature_c: float | None = None
    ocean_current_velocity_kn: float | None = None
    ocean_current_direction_deg: float | None = None
    sea_level_height_msl_m: float | None = None


class HourlyTidePoint(BaseModel):
    """Interpolated tidal height & stream phase for an hour in a coastal sailing session."""

    time_utc: datetime
    height_m: float | None = None
    state: TidalState = TidalState.UNKNOWN
    rate_m_per_hr: float | None = None
    wind_against_tide_risk: bool = False
    source: Literal["admiralty_ukho", "open_meteo_fallback", "none"] = "none"
    is_approximate: bool = False


class HourlyAssessmentPoint(BaseModel):
    """Combined hourly metrics and score for UI timelines and agent narratives."""

    hour_offset: int
    time_utc: datetime
    hour_score: int = Field(ge=0, le=100)
    wind_speed_kn: float
    wind_gusts_kn: float
    wind_direction_deg: float
    wind_compass: str
    beaufort_force: int = Field(ge=0, le=12)
    air_temp_c: float
    apparent_temp_c: float
    sea_temp_c: float | None = None
    wave_height_m: float | None = None
    swell_height_m: float | None = None
    precipitation_mm: float = 0.0
    precipitation_probability_pct: float = 0.0
    weather_code: int = 0
    visibility_km: float = 20.0
    is_day: bool = True
    tide_height_m: float | None = None
    tide_state: TidalState = TidalState.UNKNOWN
    tide_rate_m_per_hr: float | None = None
    wind_against_tide_risk: bool = False
    issues: list[str] = Field(default_factory=list)


class EvolutionAlert(BaseModel):
    """Explicit description of how sailing conditions evolve during the session."""

    severity: AlertSeverity
    category: Literal["wind", "gusts", "temperature", "tide", "waves", "weather", "daylight"]
    hour_offset: int = Field(ge=0)
    title: str
    detail: str


class AlternativeWindow(BaseModel):
    """Suggested better sailing window within the next 48 hours."""

    start_iso_utc: datetime
    end_iso_utc: datetime
    score: int = Field(ge=0, le=100)
    verdict: VerdictLevel
    summary: str


class CacheMetadata(BaseModel):
    """Observability metadata describing 24-hour cache status for an assessment."""

    weather_cache_hit: bool = False
    marine_cache_hit: bool | None = None
    tide_cache_hit: bool | None = None
    weather_fetched_at: datetime | None = None
    tide_fetched_at: datetime | None = None
    stale_fallback: bool = False
    data_degraded_notes: list[str] = Field(default_factory=list)


class SessionVerdict(BaseModel):
    """Deterministic multi-hour sailing condition verdict returned by scoring engine & agent."""

    location_id: str
    location_name: str
    is_coastal: bool
    nearest_station_name: str | None = None
    session_start_utc: datetime
    session_end_utc: datetime
    duration_hours: int = Field(ge=1, le=12)
    unit_system: UnitSystem = UnitSystem.TRADITIONAL
    verdict: VerdictLevel
    score: int = Field(ge=0, le=100)
    summary: str
    component_scores: dict[str, int] = Field(default_factory=dict)
    hourly_series: list[HourlyAssessmentPoint] = Field(default_factory=list)
    tidal_events_in_window: list[TidalEvent] = Field(default_factory=list)
    evolution_alerts: list[EvolutionAlert] = Field(default_factory=list)
    safety_flags: list[str] = Field(default_factory=list)
    best_alternative_window: AlternativeWindow | None = None
    cache_metadata: CacheMetadata = Field(default_factory=CacheMetadata)
    attribution: str = (
        "Weather & marine data: Open-Meteo (UKMO UK 2 km, ECMWF, DWD, Copernicus Marine). "
        "UK tidal predictions: UKHO ADMIRALTY UK Tidal API. "
        "Advisory only — not for primary coastal navigation."
    )


class ToolError(BaseModel):
    """Guided error envelope returned by ADK tools to instruct LLM recovery without crashing."""

    status: Literal["error"] = "error"
    error_code: str = Field(description="Machine-readable error code.")
    message: str = Field(description="Human-readable description of what failed.")
    recovery_hint: str = Field(
        description="Explicit actionable instruction telling the LLM how to recover or respond."
    )
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class AssessRequest(BaseModel):
    """Request payload for deterministic session assessment endpoint."""

    location_ids: list[str] | None = Field(
        default=None, description="Specific saved location IDs; defaults to all user locations."
    )
    start_iso_utc: datetime | None = Field(
        default=None, description="Session start time in UTC; defaults to current hour."
    )
    duration_hours: int | None = Field(
        default=None, ge=1, le=12, description="Session length in hours; defaults to user profile (4h)."
    )
    unit_system: UnitSystem | None = None
    force_refresh: bool = False


class AssessmentBatchResponse(BaseModel):
    """Dashboard response containing verdicts for one or more UK sailing locations."""

    unit_system: UnitSystem
    unit_overrides: UnitOverrides = Field(default_factory=UnitOverrides)
    generated_at_utc: datetime
    verdicts: list[SessionVerdict]


class PendingConfirmation(BaseModel):
    """Human-in-the-Loop confirmation payload surfaced to the UI when ADK pauses a tool."""

    confirmation_id: str
    tool_name: str
    action_title: str
    hint: str
    risk_level: Literal["medium", "high"] = "medium"
    payload: dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    """User message sent to the Google ADK multi-agent sailing advisor."""

    session_id: str | None = None
    message: str = Field(min_length=1, max_length=2000)
    location_id: str | None = None
    unit_system: UnitSystem | None = None
    duration_hours: int | None = Field(default=None, ge=1, le=12)


class ChatConfirmRequest(BaseModel):
    """Human-in-the-Loop confirmation decision submitted from the UI."""

    session_id: str = Field(min_length=1)
    confirmation_id: str = Field(min_length=1)
    approved: bool
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentChatResponse(BaseModel):
    """Structured response from the ADK multi-agent runtime."""

    session_id: str
    reply: str
    trace_id: str
    model_routing_summary: dict[str, str] = Field(default_factory=dict)
    verdicts: list[SessionVerdict] = Field(default_factory=list)
    pending_confirmation: PendingConfirmation | None = None
    guardrail_triggered: bool = False
