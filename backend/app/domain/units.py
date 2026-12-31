"""Deterministic unit conversions, Beaufort scale, compass points, and UK geographic helpers.

Canonical internal units used throughout storage, caching, and scoring:
- Speeds (wind, gusts, current): knots (kn)
- Temperatures (air, apparent, sea): degrees Celsius (°C)
- Heights (waves, swell, tides): metres (m)
- Distances / visibility: kilometres (km)
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.domain.schemas import (
    DistanceUnit,
    HeightUnit,
    TempUnit,
    UnitOverrides,
    UnitSystem,
    WindUnit,
)

# UK V1 geographic bounding box (covers Channel Islands, Scilly Isles, Shetland, NI)
UK_LAT_MIN = 49.5
UK_LAT_MAX = 61.0
UK_LON_MIN = -8.6
UK_LON_MAX = 2.1

KN_TO_MPH = 1.15078
KN_TO_KMH = 1.852
KN_TO_MS = 0.514444
M_TO_FT = 3.28084
KM_TO_NM = 1.0 / 1.852
KM_TO_MI = 0.621371

COMPASS_16 = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)

# Upper inclusive knot bounds for Beaufort Force 0..11; >= 64 kn is Force 12
_BEAUFORT_UPPER_KN = (0.99, 3.49, 6.49, 10.49, 16.49, 21.49, 27.49, 33.49, 40.49, 47.49, 55.49, 63.49)


@dataclass(frozen=True)
class ResolvedUnits:
    """Concrete display units after applying optional user overrides to a UnitSystem preset."""

    wind: WindUnit
    temperature: TempUnit
    height: HeightUnit
    distance: DistanceUnit


def resolve_units(
    unit_system: UnitSystem,
    overrides: UnitOverrides | None = None,
) -> ResolvedUnits:
    """Resolve concrete display units from a preset plus optional per-dimension overrides."""
    if unit_system == UnitSystem.IMPERIAL:
        base = ResolvedUnits(
            wind=WindUnit.MPH,
            temperature=TempUnit.F,
            height=HeightUnit.FT,
            distance=DistanceUnit.MI,
        )
    elif unit_system == UnitSystem.METRIC:
        base = ResolvedUnits(
            wind=WindUnit.KMH,
            temperature=TempUnit.C,
            height=HeightUnit.M,
            distance=DistanceUnit.KM,
        )
    else:
        base = ResolvedUnits(
            wind=WindUnit.KN,
            temperature=TempUnit.C,
            height=HeightUnit.M,
            distance=DistanceUnit.NM,
        )

    if overrides is None:
        return base
    return ResolvedUnits(
        wind=overrides.wind or base.wind,
        temperature=overrides.temperature or base.temperature,
        height=overrides.height or base.height,
        distance=overrides.distance or base.distance,
    )


def convert_wind_from_kn(knots: float, target: WindUnit) -> float:
    """Convert canonical knots to target wind speed unit."""
    if target == WindUnit.KN:
        return round(knots, 1)
    if target == WindUnit.MPH:
        return round(knots * KN_TO_MPH, 1)
    if target == WindUnit.KMH:
        return round(knots * KN_TO_KMH, 1)
    if target == WindUnit.MS:
        return round(knots * KN_TO_MS, 1)
    raise ValueError(f"Unsupported wind unit: {target}")


def convert_wind_to_kn(value: float, source: WindUnit) -> float:
    """Convert any supported wind speed unit into canonical knots."""
    if source == WindUnit.KN:
        return round(value, 2)
    if source == WindUnit.MPH:
        return round(value / KN_TO_MPH, 2)
    if source == WindUnit.KMH:
        return round(value / KN_TO_KMH, 2)
    if source == WindUnit.MS:
        return round(value / KN_TO_MS, 2)
    raise ValueError(f"Unsupported wind unit: {source}")


def convert_temp_from_c(celsius: float, target: TempUnit) -> float:
    """Convert canonical degrees Celsius to target temperature unit."""
    if target == TempUnit.C:
        return round(celsius, 1)
    if target == TempUnit.F:
        return round((celsius * 9.0 / 5.0) + 32.0, 1)
    raise ValueError(f"Unsupported temperature unit: {target}")


def convert_temp_to_c(value: float, source: TempUnit) -> float:
    """Convert temperature from source unit into canonical degrees Celsius."""
    if source == TempUnit.C:
        return round(value, 2)
    if source == TempUnit.F:
        return round((value - 32.0) * 5.0 / 9.0, 2)
    raise ValueError(f"Unsupported temperature unit: {source}")


def convert_height_from_m(metres: float, target: HeightUnit) -> float:
    """Convert canonical metres (wave/tide height) to target height unit."""
    if target == HeightUnit.M:
        return round(metres, 2)
    if target == HeightUnit.FT:
        return round(metres * M_TO_FT, 2)
    raise ValueError(f"Unsupported height unit: {target}")


def convert_distance_from_km(km: float, target: DistanceUnit) -> float:
    """Convert canonical kilometres to target distance/visibility unit."""
    if target == DistanceUnit.KM:
        return round(km, 1)
    if target == DistanceUnit.NM:
        return round(km * KM_TO_NM, 1)
    if target == DistanceUnit.MI:
        return round(km * KM_TO_MI, 1)
    raise ValueError(f"Unsupported distance unit: {target}")


def format_wind(knots: float, unit: WindUnit) -> str:
    """Format canonical knots into a human-readable string with unit suffix."""
    labels = {
        WindUnit.KN: "kn",
        WindUnit.MPH: "mph",
        WindUnit.KMH: "km/h",
        WindUnit.MS: "m/s",
    }
    return f"{convert_wind_from_kn(knots, unit):.1f} {labels[unit]}"


def format_temp(celsius: float, unit: TempUnit) -> str:
    """Format canonical Celsius temperature with degree symbol."""
    suffix = "°C" if unit == TempUnit.C else "°F"
    return f"{convert_temp_from_c(celsius, unit):.1f}{suffix}"


def format_height(metres: float, unit: HeightUnit) -> str:
    """Format canonical metres height into metres or feet."""
    suffix = "m" if unit == HeightUnit.M else "ft"
    return f"{convert_height_from_m(metres, unit):.2f} {suffix}"


def knots_to_beaufort(knots: float) -> int:
    """Map sustained wind speed in knots to Beaufort scale force 0..12."""
    clamped = max(0.0, knots)
    for force, upper in enumerate(_BEAUFORT_UPPER_KN):
        if clamped <= upper:
            return force
    return 12


def degrees_to_compass(degrees: float) -> str:
    """Convert true bearing in degrees (0..360) to 16-point compass rose string."""
    normalized = degrees % 360.0
    idx = int((normalized + 11.25) // 22.5) % 16
    return COMPASS_16[idx]


def angular_difference_deg(a_deg: float, b_deg: float) -> float:
    """Return smallest unsigned angular difference in degrees [0, 180]."""
    diff = abs((a_deg - b_deg) % 360.0)
    return 360.0 - diff if diff > 180.0 else diff


def is_within_uk_bounds(latitude: float, longitude: float) -> bool:
    """Return True if coordinates fall within the V1 UK sailing geographic bounds."""
    return UK_LAT_MIN <= latitude <= UK_LAT_MAX and UK_LON_MIN <= longitude <= UK_LON_MAX


def quantize_locale_key(latitude: float, longitude: float) -> str:
    """Quantize lat/lon to a 2-decimal (~1.1 km) locale key for 24-hour shared caching."""
    return f"{round(latitude, 2):.2f}_{round(longitude, 2):.2f}"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in kilometres between two WGS84 coordinates."""
    earth_radius_km = 6371.0088
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return earth_radius_km * 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
