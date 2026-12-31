"""Deterministic multi-hour sailing session scoring & tidal interpolation engine.

Performs all numeric sailing math deterministically (so the LLM never guesses
arithmetic or safety limits), evaluating how wind, gusts, air/sea temperature,
waves, daylight, weather, and (for UK coastal venues) ADMIRALTY tidal heights
evolve hour-by-hour across the entire sailing session window (default 4 hours).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from app.domain.schemas import (
    AlertSeverity,
    AlternativeWindow,
    CacheMetadata,
    EvolutionAlert,
    HourlyAssessmentPoint,
    HourlyMarinePoint,
    HourlyTidePoint,
    HourlyWeatherPoint,
    IdealConditions,
    SailingLocation,
    SessionVerdict,
    TidalEvent,
    TidalState,
    TidePreference,
    UnitOverrides,
    UnitSystem,
    VerdictLevel,
)
from app.domain.units import (
    angular_difference_deg,
    degrees_to_compass,
    format_height,
    format_temp,
    format_wind,
    knots_to_beaufort,
    resolve_units,
)

# WMO codes indicating severe thunderstorm / convective lightning hazards
THUNDERSTORM_WMO_CODES = frozenset({95, 96, 99})
FOG_WMO_CODES = frozenset({45, 48})
HEAVY_PRECIP_WMO_CODES = frozenset({65, 67, 75, 82, 86})

# Near-gale Force 7+ gust/wind threshold always flagged as maritime safety hazard
SEVERE_WIND_GUST_KN = 28.0


def interpolate_tide_at_time(
    target_utc: datetime,
    tidal_events: list[TidalEvent],
    fallback_sea_level_m: float | None = None,
) -> HourlyTidePoint:
    """Estimate tidal height, flood/ebb state, and rate at ``target_utc``.

    Uses sinusoidal interpolation (continuous analogue of the nautical Rule of Twelfths)
    between the bracketing ADMIRALTY HighWater and LowWater turning points. Falls back
    to Open-Meteo ``sea_level_height_msl`` only if ADMIRALTY events are unavailable.
    """
    valid_events = sorted(
        (e for e in tidal_events if e.height_m is not None),
        key=lambda e: e.date_time,
    )
    if len(valid_events) >= 2:
        prev_event: TidalEvent | None = None
        next_event: TidalEvent | None = None
        for idx in range(len(valid_events) - 1):
            e1, e2 = valid_events[idx], valid_events[idx + 1]
            if e1.date_time <= target_utc <= e2.date_time:
                prev_event, next_event = e1, e2
                break

        if prev_event is not None and next_event is not None:
            total_s = (next_event.date_time - prev_event.date_time).total_seconds()
            if total_s > 0 and prev_event.height_m is not None and next_event.height_m is not None:
                elapsed_s = (target_utc - prev_event.date_time).total_seconds()
                fraction = max(0.0, min(1.0, elapsed_s / total_s))
                h1 = prev_event.height_m
                h2 = next_event.height_m
                # Cosine half-wave matches harmonic tidal curve & Rule of Twelfths
                cosine_factor = (1.0 - math.cos(math.pi * fraction)) / 2.0
                height_m = h1 + (h2 - h1) * cosine_factor
                # Analytical derivative dH/dt in metres/hour
                total_hours = total_s / 3600.0
                rate_m_per_hr = ((h2 - h1) * (math.pi / 2.0) * math.sin(math.pi * fraction)) / total_hours

                if fraction <= 0.12 or fraction >= 0.88:
                    nearest = prev_event if fraction <= 0.12 else next_event
                    state = (
                        TidalState.SLACK_HIGH
                        if nearest.event_type == "HighWater"
                        else TidalState.SLACK_LOW
                    )
                elif h2 > h1:
                    state = TidalState.RISING_FLOOD
                else:
                    state = TidalState.FALLING_EBB

                return HourlyTidePoint(
                    time_utc=target_utc,
                    height_m=round(height_m, 2),
                    state=state,
                    rate_m_per_hr=round(rate_m_per_hr, 2),
                    source="admiralty_ukho",
                    is_approximate=(
                        prev_event.is_approximate_time
                        or prev_event.is_approximate_height
                        or next_event.is_approximate_time
                        or next_event.is_approximate_height
                        or prev_event.filtered
                        or next_event.filtered
                    ),
                )

    if fallback_sea_level_m is not None:
        return HourlyTidePoint(
            time_utc=target_utc,
            height_m=round(fallback_sea_level_m, 2),
            state=TidalState.UNKNOWN,
            rate_m_per_hr=None,
            source="open_meteo_fallback",
            is_approximate=True,
        )

    return HourlyTidePoint(time_utc=target_utc, source="none")


def _detect_wind_against_tide(
    wind_speed_kn: float,
    wind_dir_deg: float,
    marine: HourlyMarinePoint | None,
    tide: HourlyTidePoint,
    warn_enabled: bool,
) -> bool:
    """Detect steep chop risk when strong wind opposes ocean/tidal current flow.

    Note: Meteorological wind direction is where wind comes FROM (0°=N blowing S),
    whereas Open-Meteo ``ocean_current_direction`` is where current flows TOWARDS
    (0°=flowing N). Therefore wind blowing TOWARDS ``(wind_dir + 180) % 360``
    opposes a current flowing towards ``current_dir`` when ``wind_dir`` and
    ``current_dir`` are closely aligned (within 45°)!
    """
    if not warn_enabled or wind_speed_kn < 14.0:
        return False
    if (
        marine is not None
        and marine.ocean_current_direction_deg is not None
        and marine.ocean_current_velocity_kn is not None
        and marine.ocean_current_velocity_kn >= 0.8
        and angular_difference_deg(wind_dir_deg, marine.ocean_current_direction_deg) <= 45.0
    ):
        # Wind blowing from 225° (SW -> NE) opposes a current flowing towards 225° (SW)
        return True
    # Secondary heuristic when current direction is absent: strong wind during fast mid-tide rate
    return (
        tide.rate_m_per_hr is not None
        and abs(tide.rate_m_per_hr) >= 0.75
        and wind_speed_kn >= 16.0
        and tide.state in (TidalState.RISING_FLOOD, TidalState.FALLING_EBB)
    )


def _score_hour(
    hour_offset: int,
    weather: HourlyWeatherPoint,
    marine: HourlyMarinePoint | None,
    tide: HourlyTidePoint,
    conditions: IdealConditions,
    is_coastal: bool,
) -> tuple[HourlyAssessmentPoint, dict[str, int], list[str]]:
    """Score a single hour in the sailing session and return point, sub-scores, and hard flags."""
    issues: list[str] = []
    hard_flags: list[str] = []

    wind = weather.wind_speed_10m_kn
    gusts = weather.wind_gusts_10m_kn
    compass = degrees_to_compass(weather.wind_direction_10m_deg)
    beaufort = knots_to_beaufort(wind)

    # 1. Wind & Gust score (0..100)
    wind_score = 100
    if wind < conditions.min_wind_kn:
        deficit = conditions.min_wind_kn - wind
        wind_score -= min(55, int(deficit * 10))
        issues.append(f"Light wind ({wind:.1f} kn < ideal {conditions.min_wind_kn:.1f} kn)")
    elif wind > conditions.hard_max_wind_kn:
        wind_score = 10
        issues.append(f"Sustained wind {wind:.1f} kn exceeds hard limit {conditions.hard_max_wind_kn:.1f} kn")
        hard_flags.append(f"Hour +{hour_offset}h: Sustained wind ({wind:.1f} kn) exceeds your hard limit")
    elif wind > conditions.max_wind_kn:
        excess = wind - conditions.max_wind_kn
        wind_score -= min(45, int(excess * 10))
        issues.append(f"Wind above ideal range ({wind:.1f} kn > {conditions.max_wind_kn:.1f} kn)")

    if gusts > conditions.hard_max_gust_kn:
        wind_score = min(wind_score, 15)
        issues.append(f"Gusts {gusts:.1f} kn exceed hard limit {conditions.hard_max_gust_kn:.1f} kn")
        hard_flags.append(f"Hour +{hour_offset}h: Gusts ({gusts:.1f} kn) exceed your hard limit")
    elif gusts >= SEVERE_WIND_GUST_KN:
        wind_score = min(wind_score, 20)
        hard_flags.append(f"Hour +{hour_offset}h: Near-gale gusts ({gusts:.1f} kn / Force 7+)")
    elif gusts - wind >= 10.0 and gusts > conditions.max_wind_kn:
        wind_score -= 15
        issues.append(f"Gusty conditions (spread {gusts - wind:.1f} kn)")

    if compass in conditions.avoid_wind_directions:
        wind_score -= 25
        issues.append(f"Wind from avoided sector ({compass})")
    wind_score = max(0, min(100, wind_score))

    # 2. Temperature score (air / apparent + coastal SST)
    effective_temp = (
        weather.apparent_temperature_c if conditions.use_apparent_temp else weather.temperature_2m_c
    )
    temp_score = 100
    if effective_temp < conditions.min_air_temp_c:
        deficit = conditions.min_air_temp_c - effective_temp
        temp_score -= min(70, int(deficit * 10))
        issues.append(f"Cold air/feels-like temp ({effective_temp:.1f}°C < {conditions.min_air_temp_c:.1f}°C)")
        if deficit >= 6.0:
            hard_flags.append(f"Hour +{hour_offset}h: Severe cold exposure risk ({effective_temp:.1f}°C)")
    elif effective_temp > conditions.max_air_temp_c:
        excess = effective_temp - conditions.max_air_temp_c
        temp_score -= min(40, int(excess * 8))
        issues.append(f"Hot air temp ({effective_temp:.1f}°C > {conditions.max_air_temp_c:.1f}°C)")

    sea_temp = marine.sea_surface_temperature_c if (is_coastal and marine is not None) else None
    if is_coastal and sea_temp is not None and sea_temp < conditions.min_sea_temp_c:
        sea_deficit = conditions.min_sea_temp_c - sea_temp
        temp_score -= min(30, int(sea_deficit * 6))
        issues.append(f"Cold sea surface temp ({sea_temp:.1f}°C — cold-water shock risk)")
    temp_score = max(0, min(100, temp_score))

    # 3. Weather, visibility & daylight score
    weather_score = 100
    if weather.weather_code in THUNDERSTORM_WMO_CODES:
        weather_score = 0
        issues.append("Thunderstorm / lightning risk (WMO 95–99)")
        hard_flags.append(f"Hour +{hour_offset}h: Forecast thunderstorm / lightning hazard")
    elif weather.weather_code in FOG_WMO_CODES or weather.visibility_km < 2.0:
        weather_score -= 50
        issues.append(f"Restricted visibility ({weather.visibility_km:.1f} km)")
        if weather.visibility_km < 1.0:
            hard_flags.append(f"Hour +{hour_offset}h: Poor visibility (<1 km / dense fog)")
    elif weather.weather_code in HEAVY_PRECIP_WMO_CODES or weather.precipitation_mm >= 4.0:
        weather_score -= 35
        issues.append(f"Heavy rain ({weather.precipitation_mm:.1f} mm/h)")
    elif weather.precipitation_probability_pct >= 65.0 or weather.precipitation_mm >= 1.0:
        weather_score -= 15
        issues.append(f"Showers likely ({weather.precipitation_probability_pct:.0f}% rain chance)")

    if not weather.is_day:
        weather_score = min(weather_score, 20)
        issues.append("After sunset / darkness during session")
        hard_flags.append(f"Hour +{hour_offset}h: Session extends into darkness")
    weather_score = max(0, min(100, weather_score))

    # 4. Coastal Sea State & Tide scores (only when is_coastal=True)
    sub_scores: dict[str, int] = {
        "wind": wind_score,
        "temperature": temp_score,
        "weather": weather_score,
    }
    wind_against_tide = False
    wave_height = marine.wave_height_m if (is_coastal and marine is not None) else None
    swell_height = marine.swell_wave_height_m if (is_coastal and marine is not None) else None

    if is_coastal:
        wave_score = 100
        if wave_height is not None and wave_height > conditions.max_wave_height_m:
            excess = wave_height - conditions.max_wave_height_m
            wave_score -= min(80, int(excess * 55))
            issues.append(f"Wave height {wave_height:.2f}m exceeds limit {conditions.max_wave_height_m:.2f}m")
            if wave_height > conditions.max_wave_height_m * 1.4:
                hard_flags.append(f"Hour +{hour_offset}h: Rough sea state ({wave_height:.2f}m waves)")
        if swell_height is not None and swell_height > conditions.max_swell_height_m:
            wave_score -= 20
            issues.append(f"Swell {swell_height:.2f}m exceeds limit {conditions.max_swell_height_m:.2f}m")
        wave_score = max(0, min(100, wave_score))
        sub_scores["waves"] = wave_score

        tide_score = 100
        if (
            conditions.min_tide_height_m is not None
            and tide.height_m is not None
            and tide.height_m < conditions.min_tide_height_m
        ):
            tide_score = 15
            issues.append(
                f"Tide height {tide.height_m:.2f}m below min clearance {conditions.min_tide_height_m:.2f}m"
            )
            hard_flags.append(
                f"Hour +{hour_offset}h: Insufficient tidal depth ({tide.height_m:.2f}m < {conditions.min_tide_height_m:.2f}m)"
            )

        if tide.state != TidalState.UNKNOWN and conditions.tide_preference != TidePreference.ANY:
            pref = conditions.tide_preference
            if pref == TidePreference.RISING_FLOOD and tide.state == TidalState.FALLING_EBB:
                tide_score -= 25
                issues.append("Tide is ebbing (preferred rising/flood)")
            elif pref == TidePreference.FALLING_EBB and tide.state == TidalState.RISING_FLOOD:
                tide_score -= 25
                issues.append("Tide is flooding (preferred falling/ebb)")
            elif pref == TidePreference.AROUND_HIGH_WATER and tide.state == TidalState.SLACK_LOW:
                tide_score -= 35
                issues.append("Near Low Water (preferred around High Water)")
            elif pref == TidePreference.AVOID_LOW_WATER and tide.state == TidalState.SLACK_LOW:
                tide_score -= 40
                issues.append("Low Water window (avoid low water preference)")

        wind_against_tide = _detect_wind_against_tide(
            wind_speed_kn=wind,
            wind_dir_deg=weather.wind_direction_10m_deg,
            marine=marine,
            tide=tide,
            warn_enabled=conditions.warn_wind_against_tide,
        )
        if wind_against_tide:
            tide_score -= 25
            issues.append("Wind-against-tide chop risk")

        tide_score = max(0, min(100, tide_score))
        sub_scores["tide"] = tide_score

        weighted = (
            wind_score * 0.35
            + temp_score * 0.15
            + weather_score * 0.15
            + wave_score * 0.15
            + tide_score * 0.20
        )
    else:
        # Inland venue: omit waves and tide cleanly, re-normalizing weights to 100%
        weighted = wind_score * 0.55 + temp_score * 0.25 + weather_score * 0.20

    hour_score = int(round(weighted))
    if hard_flags:
        hour_score = min(hour_score, 35)

    point = HourlyAssessmentPoint(
        hour_offset=hour_offset,
        time_utc=weather.time_utc,
        hour_score=hour_score,
        wind_speed_kn=round(wind, 1),
        wind_gusts_kn=round(gusts, 1),
        wind_direction_deg=round(weather.wind_direction_10m_deg, 1),
        wind_compass=compass,
        beaufort_force=beaufort,
        air_temp_c=round(weather.temperature_2m_c, 1),
        apparent_temp_c=round(weather.apparent_temperature_c, 1),
        sea_temp_c=round(sea_temp, 1) if sea_temp is not None else None,
        wave_height_m=round(wave_height, 2) if wave_height is not None else None,
        swell_height_m=round(swell_height, 2) if swell_height is not None else None,
        precipitation_mm=round(weather.precipitation_mm, 1),
        precipitation_probability_pct=round(weather.precipitation_probability_pct, 0),
        weather_code=weather.weather_code,
        visibility_km=round(weather.visibility_km, 1),
        is_day=weather.is_day,
        tide_height_m=tide.height_m if is_coastal else None,
        tide_state=tide.state if is_coastal else TidalState.UNKNOWN,
        tide_rate_m_per_hr=tide.rate_m_per_hr if is_coastal else None,
        wind_against_tide_risk=wind_against_tide,
        issues=issues,
    )
    return point, sub_scores, hard_flags


def _build_evolution_alerts(
    series: list[HourlyAssessmentPoint],
    conditions: IdealConditions,
    unit_system: UnitSystem,
    unit_overrides: UnitOverrides | None,
    is_coastal: bool,
) -> list[EvolutionAlert]:
    """Detect meaningful condition changes across the sailing session (start -> end)."""
    if len(series) < 2:
        return []

    units = resolve_units(unit_system, unit_overrides)
    alerts: list[EvolutionAlert] = []
    start = series[0]
    end = series[-1]

    # 1. Wind building or dying across session
    peak_wind_pt = max(series, key=lambda p: p.wind_speed_kn)
    peak_gust_pt = max(series, key=lambda p: p.wind_gusts_kn)
    if peak_wind_pt.wind_speed_kn - start.wind_speed_kn >= 5.0:
        sev = (
            AlertSeverity.HAZARD
            if peak_wind_pt.wind_speed_kn > conditions.hard_max_wind_kn
            else AlertSeverity.WARNING
        )
        alerts.append(
            EvolutionAlert(
                severity=sev,
                category="wind",
                hour_offset=peak_wind_pt.hour_offset,
                title=f"Wind builds by Hour +{peak_wind_pt.hour_offset}h",
                detail=(
                    f"Sustained wind increases from {format_wind(start.wind_speed_kn, units.wind)} "
                    f"at launch to {format_wind(peak_wind_pt.wind_speed_kn, units.wind)} "
                    f"by Hour +{peak_wind_pt.hour_offset}h."
                ),
            )
        )
    elif start.wind_speed_kn - end.wind_speed_kn >= 5.0 and end.wind_speed_kn < conditions.min_wind_kn:
        alerts.append(
            EvolutionAlert(
                severity=AlertSeverity.WARNING,
                category="wind",
                hour_offset=end.hour_offset,
                title="Wind eases below ideal range later",
                detail=(
                    f"Wind drops from {format_wind(start.wind_speed_kn, units.wind)} to "
                    f"{format_wind(end.wind_speed_kn, units.wind)} by session end."
                ),
            )
        )

    # 2. Gust threshold breach mid-session
    if (
        start.wind_gusts_kn <= conditions.hard_max_gust_kn
        and peak_gust_pt.wind_gusts_kn > conditions.hard_max_gust_kn
    ):
        alerts.append(
            EvolutionAlert(
                severity=AlertSeverity.HAZARD,
                category="gusts",
                hour_offset=peak_gust_pt.hour_offset,
                title=f"Gusts exceed your limit at Hour +{peak_gust_pt.hour_offset}h",
                detail=(
                    f"Gusts climb from {format_wind(start.wind_gusts_kn, units.wind)} to "
                    f"{format_wind(peak_gust_pt.wind_gusts_kn, units.wind)} "
                    f"(limit {format_wind(conditions.hard_max_gust_kn, units.wind)})."
                ),
            )
        )

    # 3. Wind direction shift >= 45 degrees
    for pt in series[1:]:
        shift = angular_difference_deg(start.wind_direction_deg, pt.wind_direction_deg)
        if shift >= 45.0:
            alerts.append(
                EvolutionAlert(
                    severity=AlertSeverity.INFO,
                    category="wind",
                    hour_offset=pt.hour_offset,
                    title=f"Significant wind shift ({start.wind_compass} -> {pt.wind_compass})",
                    detail=(
                        f"Wind shifts by {shift:.0f}° from {start.wind_compass} at launch "
                        f"to {pt.wind_compass} by Hour +{pt.hour_offset}h."
                    ),
                )
            )
            break

    # 4. Temperature drop across session
    min_temp_pt = min(series, key=lambda p: p.air_temp_c)
    if start.air_temp_c - min_temp_pt.air_temp_c >= 3.0:
        sev = (
            AlertSeverity.WARNING
            if min_temp_pt.air_temp_c < conditions.min_air_temp_c
            else AlertSeverity.INFO
        )
        alerts.append(
            EvolutionAlert(
                severity=sev,
                category="temperature",
                hour_offset=min_temp_pt.hour_offset,
                title=f"Cooling trend by Hour +{min_temp_pt.hour_offset}h",
                detail=(
                    f"Air temperature drops from {format_temp(start.air_temp_c, units.temperature)} "
                    f"to {format_temp(min_temp_pt.air_temp_c, units.temperature)}."
                ),
            )
        )

    # 5. Coastal tide transitions, drying depth, and wind-over-tide
    if is_coastal:
        tide_states_seen: list[tuple[int, TidalState]] = [
            (p.hour_offset, p.tide_state) for p in series if p.tide_state != TidalState.UNKNOWN
        ]
        if tide_states_seen:
            first_state = tide_states_seen[0][1]
            for offset, state in tide_states_seen[1:]:
                if (
                    first_state == TidalState.RISING_FLOOD
                    and state in (TidalState.SLACK_HIGH, TidalState.FALLING_EBB)
                ) or (
                    first_state == TidalState.FALLING_EBB
                    and state in (TidalState.SLACK_LOW, TidalState.RISING_FLOOD)
                ):
                    alerts.append(
                        EvolutionAlert(
                            severity=AlertSeverity.INFO,
                            category="tide",
                            hour_offset=offset,
                            title=f"Tide turns mid-session (Hour +{offset}h)",
                            detail=(
                                f"Tidal phase transitions from {first_state.value.replace('_', ' ')} "
                                f"to {state.value.replace('_', ' ')} during your session."
                            ),
                        )
                    )
                    break

        if conditions.min_tide_height_m is not None:
            low_pt = next(
                (
                    p
                    for p in series
                    if p.tide_height_m is not None and p.tide_height_m < conditions.min_tide_height_m
                ),
                None,
            )
            if low_pt is not None and low_pt.tide_height_m is not None:
                alerts.append(
                    EvolutionAlert(
                        severity=AlertSeverity.HAZARD,
                        category="tide",
                        hour_offset=low_pt.hour_offset,
                        title=f"Tide drops below clearance at Hour +{low_pt.hour_offset}h",
                        detail=(
                            f"Estimated tide height {format_height(low_pt.tide_height_m, units.height)} "
                            f"falls below your {format_height(conditions.min_tide_height_m, units.height)} minimum."
                        ),
                    )
                )

        wot_pt = next((p for p in series if p.wind_against_tide_risk), None)
        if wot_pt is not None:
            alerts.append(
                EvolutionAlert(
                    severity=AlertSeverity.WARNING,
                    category="tide",
                    hour_offset=wot_pt.hour_offset,
                    title=f"Wind-against-tide chop at Hour +{wot_pt.hour_offset}h",
                    detail=(
                        f"{format_wind(wot_pt.wind_speed_kn, units.wind)} wind opposing tidal stream "
                        "may kick up steep, uncomfortable chop."
                    ),
                )
            )

    # 6. Daylight loss mid-session
    if start.is_day:
        dark_pt = next((p for p in series[1:] if not p.is_day), None)
        if dark_pt is not None:
            alerts.append(
                EvolutionAlert(
                    severity=AlertSeverity.HAZARD,
                    category="daylight",
                    hour_offset=dark_pt.hour_offset,
                    title=f"Sunset / darkness by Hour +{dark_pt.hour_offset}h",
                    detail="Plan an earlier return before darkness arrives.",
                )
            )

    return alerts


def _evaluate_window_core(
    location: SailingLocation,
    conditions: IdealConditions,
    weather_by_hour: dict[datetime, HourlyWeatherPoint],
    marine_by_hour: dict[datetime, HourlyMarinePoint],
    tidal_events: list[TidalEvent],
    start_utc: datetime,
    duration_hours: int,
    unit_system: UnitSystem,
    unit_overrides: UnitOverrides | None,
) -> tuple[VerdictLevel, int, dict[str, int], list[HourlyAssessmentPoint], list[EvolutionAlert], list[str]]:
    """Core window evaluation shared by primary assessment and alternative-window search."""
    # Evaluate T+0 through T+duration inclusive (e.g. 4h session -> 5 hourly checkpoints)
    series: list[HourlyAssessmentPoint] = []
    sub_score_accum: dict[str, list[int]] = {}
    safety_flags: list[str] = []

    for offset in range(duration_hours + 1):
        slot = start_utc + timedelta(hours=offset)
        wx = weather_by_hour.get(slot)
        if wx is None:
            continue
        marine = marine_by_hour.get(slot) if location.is_coastal else None
        tide = (
            interpolate_tide_at_time(
                slot,
                tidal_events,
                fallback_sea_level_m=marine.sea_level_height_msl_m if marine else None,
            )
            if location.is_coastal
            else HourlyTidePoint(time_utc=slot, source="none")
        )
        point, subs, flags = _score_hour(offset, wx, marine, tide, conditions, location.is_coastal)
        series.append(point)
        for k, v in subs.items():
            sub_score_accum.setdefault(k, []).append(v)
        safety_flags.extend(flags)

    if not series:
        raise ValueError("No forecast data available for the requested session window.")

    avg_score = sum(p.hour_score for p in series) / len(series)
    min_hour_score = min(p.hour_score for p in series)
    # Weight worst hour heavily (40%) so a severe late-session deterioration cannot hide behind a calm launch
    combined_score = int(round(avg_score * 0.6 + min_hour_score * 0.4))

    component_scores = {
        k: int(round(sum(vals) / len(vals))) for k, vals in sub_score_accum.items()
    }
    alerts = _build_evolution_alerts(series, conditions, unit_system, unit_overrides, location.is_coastal)

    if safety_flags:
        verdict = VerdictLevel.NO_GO
        combined_score = min(combined_score, 40)
    elif combined_score >= 75 and not any(a.severity == AlertSeverity.HAZARD for a in alerts):
        verdict = VerdictLevel.GO
    elif combined_score >= 45:
        verdict = VerdictLevel.MARGINAL
    else:
        verdict = VerdictLevel.NO_GO

    return verdict, combined_score, component_scores, series, alerts, safety_flags


def evaluate_session(
    location: SailingLocation,
    conditions: IdealConditions,
    hourly_weather: list[HourlyWeatherPoint],
    hourly_marine: list[HourlyMarinePoint] | None,
    tidal_events: list[TidalEvent],
    start_utc: datetime,
    duration_hours: int = 4,
    unit_system: UnitSystem = UnitSystem.TRADITIONAL,
    unit_overrides: UnitOverrides | None = None,
    cache_metadata: CacheMetadata | None = None,
) -> SessionVerdict:
    """Deterministically evaluate sailing conditions across a multi-hour session window.

    Args:
        location: Saved UK sailing venue (coastal or inland).
        conditions: Effective ideal conditions (location override or user defaults).
        hourly_weather: Canonical hourly weather data from Open-Meteo Forecast API.
        hourly_marine: Optional canonical hourly marine data for coastal venues.
        tidal_events: ADMIRALTY High/Low Water events (empty for inland venues).
        start_utc: Session start timestamp in UTC (snapped to the top of the hour).
        duration_hours: Planned session duration (default 4, valid 1..12).
        unit_system: Preferred display unit preset for summary text.
        unit_overrides: Optional granular unit overrides.
        cache_metadata: 24-hour cache hit/miss and freshness metadata.

    Returns:
        Complete ``SessionVerdict`` with hourly series, evolution alerts, safety flags,
        and an optional better alternative window within the next 48 hours.
    """
    snapped_start = start_utc.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    session_end = snapped_start + timedelta(hours=duration_hours)

    weather_by_hour = {
        pt.time_utc.astimezone(UTC).replace(minute=0, second=0, microsecond=0): pt
        for pt in hourly_weather
    }
    marine_by_hour = {
        pt.time_utc.astimezone(UTC).replace(minute=0, second=0, microsecond=0): pt
        for pt in (hourly_marine or [])
    }

    verdict, score, comp_scores, series, alerts, safety_flags = _evaluate_window_core(
        location=location,
        conditions=conditions,
        weather_by_hour=weather_by_hour,
        marine_by_hour=marine_by_hour,
        tidal_events=tidal_events,
        start_utc=snapped_start,
        duration_hours=duration_hours,
        unit_system=unit_system,
        unit_overrides=unit_overrides,
    )

    # Filter tidal events within +/- 3 hours of the session for display context
    window_tides = [
        e
        for e in tidal_events
        if (snapped_start - timedelta(hours=3)) <= e.date_time <= (session_end + timedelta(hours=3))
    ]

    # Search next 48 hours (daylight windows) for a better alternative when MARGINAL / NO_GO
    best_alt: AlternativeWindow | None = None
    if verdict != VerdictLevel.GO:
        best_alt_score = score + 10  # Must meaningfully improve over requested window
        for shift_h in range(2, 49, 2):
            cand_start = snapped_start + timedelta(hours=shift_h)
            if cand_start not in weather_by_hour:
                continue
            try:
                c_verdict, c_score, _, c_series, _, c_flags = _evaluate_window_core(
                    location=location,
                    conditions=conditions,
                    weather_by_hour=weather_by_hour,
                    marine_by_hour=marine_by_hour,
                    tidal_events=tidal_events,
                    start_utc=cand_start,
                    duration_hours=duration_hours,
                    unit_system=unit_system,
                    unit_overrides=unit_overrides,
                )
            except ValueError:
                continue
            if c_score > best_alt_score and not c_flags and all(p.is_day for p in c_series):
                best_alt_score = c_score
                units = resolve_units(unit_system, unit_overrides)
                avg_w = sum(p.wind_speed_kn for p in c_series) / len(c_series)
                avg_t = sum(p.air_temp_c for p in c_series) / len(c_series)
                best_alt = AlternativeWindow(
                    start_iso_utc=cand_start,
                    end_iso_utc=cand_start + timedelta(hours=duration_hours),
                    score=c_score,
                    verdict=c_verdict,
                    summary=(
                        f"Score {c_score}/100 ({c_verdict.value}): avg wind "
                        f"{format_wind(avg_w, units.wind)}, air temp "
                        f"{format_temp(avg_t, units.temperature)}."
                    ),
                )

    units = resolve_units(unit_system, unit_overrides)
    start_pt = series[0]
    end_pt = series[-1]
    max_gust = max(p.wind_gusts_kn for p in series)
    tide_phrase = ""
    if location.is_coastal and start_pt.tide_state != TidalState.UNKNOWN:
        tide_phrase = f" Tide starts {start_pt.tide_state.value.replace('_', ' ')}."
    elif not location.is_coastal:
        tide_phrase = " Inland venue (tidal factors omitted)."

    summary = (
        f"{verdict.value} ({score}/100) for {location.name} over {duration_hours}h: "
        f"wind {format_wind(start_pt.wind_speed_kn, units.wind)} -> "
        f"{format_wind(end_pt.wind_speed_kn, units.wind)} "
        f"(gusts to {format_wind(max_gust, units.wind)}), "
        f"air temp {format_temp(start_pt.air_temp_c, units.temperature)} -> "
        f"{format_temp(end_pt.air_temp_c, units.temperature)}."
        f"{tide_phrase}"
    )

    return SessionVerdict(
        location_id=location.id,
        location_name=location.name,
        is_coastal=location.is_coastal,
        nearest_station_name=location.nearest_station_name,
        session_start_utc=snapped_start,
        session_end_utc=session_end,
        duration_hours=duration_hours,
        unit_system=unit_system,
        verdict=verdict,
        score=score,
        summary=summary,
        component_scores=comp_scores,
        hourly_series=series,
        tidal_events_in_window=window_tides,
        evolution_alerts=alerts,
        safety_flags=safety_flags,
        best_alternative_window=best_alt,
        cache_metadata=cache_metadata or CacheMetadata(),
    )
