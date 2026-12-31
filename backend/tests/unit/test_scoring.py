"""Unit tests for deterministic 4-hour sailing session scoring & tidal interpolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.schemas import (
    HourlyMarinePoint,
    HourlyWeatherPoint,
    IdealConditions,
    SailingLocation,
    TidalEvent,
    TidalState,
    UnitSystem,
    VerdictLevel,
)
from app.domain.scoring import evaluate_session, interpolate_tide_at_time


def _make_location(coastal: bool = True) -> SailingLocation:
    if coastal:
        return SailingLocation(
            id="cowes",
            name="Cowes (The Solent)",
            latitude=50.763,
            longitude=-1.300,
            locale_key="50.76_-1.30",
            is_coastal=True,
            nearest_station_id="0060",
            nearest_station_name="Cowes",
            station_distance_km=0.4,
        )
    return SailingLocation(
        id="rutland",
        name="Rutland Water",
        latitude=52.659,
        longitude=-0.640,
        locale_key="52.66_-0.64",
        is_coastal=False,
    )


def test_sinusoidal_tidal_interpolation_rule_of_twelfths() -> None:
    t0 = datetime(2026, 7, 1, 6, 0, tzinfo=UTC)
    events = [
        TidalEvent(event_type="LowWater", date_time=t0, height_m=1.0),
        TidalEvent(event_type="HighWater", date_time=t0 + timedelta(hours=6), height_m=4.6),
        TidalEvent(event_type="LowWater", date_time=t0 + timedelta(hours=12), height_m=1.0),
    ]
    mid_flood = interpolate_tide_at_time(t0 + timedelta(hours=3), events)
    assert mid_flood.state == TidalState.RISING_FLOOD
    assert mid_flood.height_m == pytest.approx(2.8, abs=0.05)
    assert mid_flood.rate_m_per_hr is not None and mid_flood.rate_m_per_hr > 0.8

    near_high = interpolate_tide_at_time(t0 + timedelta(hours=5, minutes=45), events)
    assert near_high.state == TidalState.SLACK_HIGH
    assert near_high.height_m is not None and near_high.height_m > 4.4

    mid_ebb = interpolate_tide_at_time(t0 + timedelta(hours=9), events)
    assert mid_ebb.state == TidalState.FALLING_EBB
    assert mid_ebb.rate_m_per_hr is not None and mid_ebb.rate_m_per_hr < -0.8


def test_coastal_good_4h_session_scores_go() -> None:
    start = datetime(2026, 7, 1, 9, 0, tzinfo=UTC)
    weather = [
        HourlyWeatherPoint(
            time_utc=start + timedelta(hours=h),
            temperature_2m_c=18.0,
            apparent_temperature_c=17.5,
            wind_speed_10m_kn=12.0,
            wind_gusts_10m_kn=15.0,
            wind_direction_10m_deg=225.0,
            is_day=True,
        )
        for h in range(8)
    ]
    marine = [
        HourlyMarinePoint(
            time_utc=start + timedelta(hours=h),
            wave_height_m=0.5,
            swell_wave_height_m=0.4,
            sea_surface_temperature_c=16.0,
            ocean_current_velocity_kn=0.5,
            ocean_current_direction_deg=45.0,  # Flowing with SW wind -> smooth
        )
        for h in range(8)
    ]
    tides = [
        TidalEvent(event_type="LowWater", date_time=start - timedelta(hours=2), height_m=1.2),
        TidalEvent(event_type="HighWater", date_time=start + timedelta(hours=4), height_m=4.2),
    ]

    verdict = evaluate_session(
        location=_make_location(coastal=True),
        conditions=IdealConditions(),
        hourly_weather=weather,
        hourly_marine=marine,
        tidal_events=tides,
        start_utc=start,
        duration_hours=4,
    )
    assert verdict.verdict == VerdictLevel.GO
    assert verdict.score >= 85
    assert len(verdict.hourly_series) == 5  # T+0..T+4 inclusive
    assert "tide" in verdict.component_scores
    assert "waves" in verdict.component_scores


def test_deteriorating_4h_session_flags_hour3_gust_breach_and_wind_against_tide() -> None:
    start = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)
    # Calm launch, then wind builds sharply and gusts breach 20 kn user limit at T+3h
    weather = []
    marine = []
    for h in range(36):
        is_bad_window = 2 <= h <= 5
        wind = 19.0 if is_bad_window else 12.0
        gust = 26.0 if h == 3 else (22.0 if is_bad_window else 15.0)
        weather.append(
            HourlyWeatherPoint(
                time_utc=start + timedelta(hours=h),
                temperature_2m_c=16.0 - (4.0 if h == 4 else 0.0),
                apparent_temperature_c=15.0 - (4.0 if h == 4 else 0.0),
                wind_speed_10m_kn=wind,
                wind_gusts_10m_kn=gust,
                wind_direction_10m_deg=225.0,
                is_day=True,
            )
        )
        marine.append(
            HourlyMarinePoint(
                time_utc=start + timedelta(hours=h),
                wave_height_m=0.8,
                sea_surface_temperature_c=15.0,
                ocean_current_velocity_kn=1.4 if is_bad_window else 0.4,
                # Opposing SW wind (blowing from 225 -> NE) when current flows towards 225 (SW)
                ocean_current_direction_deg=225.0 if is_bad_window else 45.0,
            )
        )
    tides = [
        TidalEvent(event_type="LowWater", date_time=start - timedelta(hours=3), height_m=1.0),
        TidalEvent(event_type="HighWater", date_time=start + timedelta(hours=2), height_m=4.3),
        TidalEvent(event_type="LowWater", date_time=start + timedelta(hours=8), height_m=1.1),
    ]
    conditions = IdealConditions(hard_max_gust_kn=20.0, hard_max_wind_kn=20.0, max_wind_kn=16.0)

    verdict = evaluate_session(
        location=_make_location(coastal=True),
        conditions=conditions,
        hourly_weather=weather,
        hourly_marine=marine,
        tidal_events=tides,
        start_utc=start,
        duration_hours=4,
        unit_system=UnitSystem.IMPERIAL,
    )
    assert verdict.verdict == VerdictLevel.NO_GO
    assert any("Hour +3h" in f for f in verdict.safety_flags)
    assert any(a.category == "gusts" and a.hour_offset == 3 for a in verdict.evolution_alerts)
    assert any(a.category == "tide" and "Wind-against-tide" in a.title for a in verdict.evolution_alerts)
    assert "mph" in verdict.summary
    # Should suggest a better alternative window after the squall clears
    assert verdict.best_alternative_window is not None
    assert verdict.best_alternative_window.verdict == VerdictLevel.GO


def test_inland_venue_omits_tides_and_waves_cleanly() -> None:
    start = datetime(2026, 7, 1, 11, 0, tzinfo=UTC)
    weather = [
        HourlyWeatherPoint(
            time_utc=start + timedelta(hours=h),
            temperature_2m_c=17.0,
            apparent_temperature_c=16.5,
            wind_speed_10m_kn=11.0,
            wind_gusts_10m_kn=14.0,
            wind_direction_10m_deg=240.0,
            is_day=True,
        )
        for h in range(6)
    ]
    verdict = evaluate_session(
        location=_make_location(coastal=False),
        conditions=IdealConditions(),
        hourly_weather=weather,
        hourly_marine=None,
        tidal_events=[],
        start_utc=start,
        duration_hours=4,
    )
    assert verdict.verdict == VerdictLevel.GO
    assert verdict.is_coastal is False
    assert "tide" not in verdict.component_scores
    assert "waves" not in verdict.component_scores
    assert all(pt.tide_height_m is None for pt in verdict.hourly_series)
    assert "Inland venue" in verdict.summary
