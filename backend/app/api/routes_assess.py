"""Deterministic multi-hour sailing condition assessment & read-only UK Demo endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.auth import AuthenticatedUser, get_current_user
from app.clients.environmental_service import (
    EnvironmentalDataService,
    ForceRefreshCooldownError,
)
from app.clients.open_meteo import OpenMeteoApiError
from app.domain.schemas import (
    AssessmentBatchResponse,
    AssessRequest,
    CacheMetadata,
    HourlyMarinePoint,
    HourlyWeatherPoint,
    IdealConditions,
    SailingLocation,
    SessionVerdict,
    TidalEvent,
    UnitSystem,
    UserProfile,
)
from app.domain.scoring import evaluate_session
from app.storage.firestore_repo import get_repository

router = APIRouter(prefix="/api/v1", tags=["assessment"])


def _build_synthetic_demo_batch(
    unit_system: UnitSystem,
    duration_hours: int,
    start_offset_hours: int = 0,
) -> AssessmentBatchResponse:
    """Generate realistic synthetic UK coastal + inland assessments for public read-only Demo Mode."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    # Anchor daytime demo window at 10:00 UTC today/tomorrow so demo always shows rich daylight dynamics
    base = now.replace(hour=10)
    if base < now - timedelta(hours=2):
        base += timedelta(days=1)
    session_start = base + timedelta(hours=start_offset_hours)

    # Synthetic 48h series for Cowes (Coastal Solent: ideal launch, wind builds & tide turns to ebb at Hour +3h)
    cowes = SailingLocation(
        id="demo_cowes",
        name="Cowes (The Solent)",
        latitude=50.763,
        longitude=-1.300,
        locale_key="50.76_-1.30",
        is_coastal=True,
        nearest_station_id="0060",
        nearest_station_name="Cowes",
        station_distance_km=0.4,
    )
    cowes_wx: list[HourlyWeatherPoint] = []
    cowes_marine: list[HourlyMarinePoint] = []
    for h in range(48):
        t = base + timedelta(hours=h)
        # Morning hours 0..2 ideal (11-15 kn); hours 3..5 freshening with gusts to 23 kn & opposing ebb
        is_fresh = 3 <= h <= 5
        wind_kn = 11.5 + (h * 2.1 if h <= 4 else 1.5 if h < 10 else 2.0)
        if h >= 6:
            wind_kn = 12.5
        gust_kn = wind_kn + (6.5 if is_fresh else 3.0)
        air_c = 16.5 - (0.8 * min(h, 4)) if h <= 5 else 17.0
        cowes_wx.append(
            HourlyWeatherPoint(
                time_utc=t,
                temperature_2m_c=round(air_c, 1),
                apparent_temperature_c=round(air_c - 1.2, 1),
                wind_speed_10m_kn=round(wind_kn, 1),
                wind_gusts_10m_kn=round(gust_kn, 1),
                wind_direction_10m_deg=225.0 if h < 3 else 250.0,
                precipitation_mm=0.0 if h < 4 else 0.4,
                precipitation_probability_pct=15.0 if h < 3 else 45.0,
                weather_code=2 if h < 3 else 3,
                visibility_km=18.0,
                pressure_msl_hpa=1014.0 - (0.5 * min(h, 5)),
                is_day=True,
            )
        )
        cowes_marine.append(
            HourlyMarinePoint(
                time_utc=t,
                wave_height_m=0.55 if h < 3 else 1.05,
                wave_direction_deg=230.0,
                wave_period_s=5.2,
                swell_wave_height_m=0.35,
                swell_wave_period_s=7.5,
                sea_surface_temperature_c=14.8,
                ocean_current_velocity_kn=0.6 if h < 3 else 1.5,
                ocean_current_direction_deg=45.0 if h < 3 else 245.0,  # Opposes WSW wind on ebb
                sea_level_height_msl_m=0.8,
            )
        )

    cowes_tides = [
        TidalEvent(event_type="LowWater", date_time=base - timedelta(hours=3), height_m=1.1),
        TidalEvent(event_type="HighWater", date_time=base + timedelta(hours=2, minutes=30), height_m=4.3),
        TidalEvent(event_type="LowWater", date_time=base + timedelta(hours=8, minutes=45), height_m=1.0),
        TidalEvent(event_type="HighWater", date_time=base + timedelta(hours=15), height_m=4.4),
    ]

    # Synthetic 48h series for Rutland Water (UK Inland reservoir: steady breeze, GO verdict, tides omitted)
    rutland = SailingLocation(
        id="demo_rutland",
        name="Rutland Water",
        latitude=52.659,
        longitude=-0.640,
        locale_key="52.66_-0.64",
        is_coastal=False,
    )
    rutland_wx = [
        HourlyWeatherPoint(
            time_utc=base + timedelta(hours=h),
            temperature_2m_c=round(16.0 + (0.4 * min(h, 3)), 1),
            apparent_temperature_c=round(15.2 + (0.3 * min(h, 3)), 1),
            wind_speed_10m_kn=round(10.5 + (0.6 * (h % 4)), 1),
            wind_gusts_10m_kn=round(13.5 + (0.8 * (h % 4)), 1),
            wind_direction_10m_deg=235.0,
            precipitation_mm=0.0,
            precipitation_probability_pct=10.0,
            weather_code=1,
            visibility_km=22.0,
            pressure_msl_hpa=1018.0,
            is_day=True,
        )
        for h in range(48)
    ]

    demo_cache = CacheMetadata(
        weather_cache_hit=True,
        marine_cache_hit=True,
        tide_cache_hit=True,
        weather_fetched_at=now - timedelta(hours=2),
        tide_fetched_at=now - timedelta(hours=2),
    )

    conditions = IdealConditions()
    v_cowes = evaluate_session(
        location=cowes,
        conditions=conditions,
        hourly_weather=cowes_wx,
        hourly_marine=cowes_marine,
        tidal_events=cowes_tides,
        start_utc=session_start,
        duration_hours=duration_hours,
        unit_system=unit_system,
        cache_metadata=demo_cache,
    )
    v_rutland = evaluate_session(
        location=rutland,
        conditions=conditions,
        hourly_weather=rutland_wx,
        hourly_marine=None,
        tidal_events=[],
        start_utc=session_start,
        duration_hours=duration_hours,
        unit_system=unit_system,
        cache_metadata=CacheMetadata(
            weather_cache_hit=True,
            marine_cache_hit=None,
            tide_cache_hit=None,
            weather_fetched_at=now - timedelta(hours=2),
        ),
    )
    return AssessmentBatchResponse(
        unit_system=unit_system,
        generated_at_utc=now,
        verdicts=[v_cowes, v_rutland],
    )


@router.get("/demo/assess", response_model=AssessmentBatchResponse)
async def get_demo_assessment(
    unit_system: Annotated[UnitSystem, Query()] = UnitSystem.TRADITIONAL,
    duration_hours: Annotated[int, Query(ge=1, le=12)] = 4,
    start_offset_hours: Annotated[int, Query(ge=0, le=24)] = 0,
) -> AssessmentBatchResponse:
    """Public read-only synthetic UK demo showing coastal (Cowes) & inland (Rutland Water) verdicts."""
    return _build_synthetic_demo_batch(unit_system, duration_hours, start_offset_hours)


@router.post("/assess", response_model=AssessmentBatchResponse)
async def assess_saved_locations(
    body: AssessRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> AssessmentBatchResponse:
    """Deterministically assess one or all of the authenticated sailor's UK locations."""
    repo = get_repository()
    profile = await repo.get_profile(user.uid) or UserProfile(
        uid=user.uid, display_name=user.display_name
    )
    saved = await repo.list_locations(user.uid)
    if body.location_ids:
        wanted = set(body.location_ids)
        locations = [loc for loc in saved if loc.id in wanted]
        if not locations:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": {"code": "LOCATION_NOT_FOUND", "message": "Requested location IDs not found for this user."}},
            )
    else:
        locations = saved

    effective_units = body.unit_system or profile.unit_system
    effective_duration = body.duration_hours or profile.default_session_hours
    start_dt = (body.start_iso_utc or datetime.now(UTC)).astimezone(UTC)

    env_service = EnvironmentalDataService(repo=repo)
    verdicts: list[SessionVerdict] = []

    for loc in locations:
        try:
            wx, marine, tides, cache_meta = await env_service.build_location_data(
                loc, force_refresh=body.force_refresh
            )
        except ForceRefreshCooldownError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"error": {"code": "FORCE_REFRESH_COOLDOWN", "message": str(exc)}},
            ) from exc
        except OpenMeteoApiError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": {"code": exc.error_code, "message": exc.message}},
            ) from exc

        verdict = evaluate_session(
            location=loc,
            conditions=loc.custom_conditions or profile.ideal_conditions,
            hourly_weather=wx,
            hourly_marine=marine,
            tidal_events=tides,
            start_utc=start_dt,
            duration_hours=effective_duration,
            unit_system=effective_units,
            unit_overrides=profile.unit_overrides,
            cache_metadata=cache_meta,
        )
        verdicts.append(verdict)

    return AssessmentBatchResponse(
        unit_system=effective_units,
        unit_overrides=profile.unit_overrides,
        generated_at_utc=datetime.now(UTC),
        verdicts=verdicts,
    )
