"""Unit tests for canonical unit conversions, Beaufort scale, compass rose, and UK geo math."""

from __future__ import annotations

import pytest

from app.domain.schemas import (
    DistanceUnit,
    HeightUnit,
    TempUnit,
    UnitOverrides,
    UnitSystem,
    WindUnit,
)
from app.domain.units import (
    angular_difference_deg,
    convert_distance_from_km,
    convert_height_from_m,
    convert_temp_from_c,
    convert_temp_to_c,
    convert_wind_from_kn,
    convert_wind_to_kn,
    degrees_to_compass,
    haversine_km,
    is_within_uk_bounds,
    knots_to_beaufort,
    quantize_locale_key,
    resolve_units,
)


def test_unit_presets_and_overrides() -> None:
    trad = resolve_units(UnitSystem.TRADITIONAL)
    assert (trad.wind, trad.temperature, trad.height, trad.distance) == (
        WindUnit.KN,
        TempUnit.C,
        HeightUnit.M,
        DistanceUnit.NM,
    )

    imp = resolve_units(UnitSystem.IMPERIAL)
    assert (imp.wind, imp.temperature, imp.height, imp.distance) == (
        WindUnit.MPH,
        TempUnit.F,
        HeightUnit.FT,
        DistanceUnit.MI,
    )

    met = resolve_units(UnitSystem.METRIC)
    assert (met.wind, met.temperature, met.height, met.distance) == (
        WindUnit.KMH,
        TempUnit.C,
        HeightUnit.M,
        DistanceUnit.KM,
    )

    hybrid = resolve_units(
        UnitSystem.TRADITIONAL,
        UnitOverrides(temperature=TempUnit.F, height=HeightUnit.FT),
    )
    assert hybrid.wind == WindUnit.KN
    assert hybrid.temperature == TempUnit.F
    assert hybrid.height == HeightUnit.FT


def test_exact_conversions_and_roundtrips() -> None:
    assert convert_wind_from_kn(10.0, WindUnit.MPH) == pytest.approx(11.5, abs=0.1)
    assert convert_wind_from_kn(10.0, WindUnit.KMH) == pytest.approx(18.5, abs=0.1)
    assert convert_wind_from_kn(10.0, WindUnit.MS) == pytest.approx(5.1, abs=0.1)
    assert convert_wind_to_kn(18.52, WindUnit.KMH) == pytest.approx(10.0, abs=0.05)

    assert convert_temp_from_c(0.0, TempUnit.F) == 32.0
    assert convert_temp_from_c(20.0, TempUnit.F) == 68.0
    assert convert_temp_to_c(68.0, TempUnit.F) == 20.0

    assert convert_height_from_m(2.0, HeightUnit.FT) == pytest.approx(6.56, abs=0.02)
    assert convert_distance_from_km(18.52, DistanceUnit.NM) == pytest.approx(10.0, abs=0.1)
    assert convert_distance_from_km(10.0, DistanceUnit.MI) == pytest.approx(6.2, abs=0.1)


def test_beaufort_compass_and_angular_difference() -> None:
    assert knots_to_beaufort(0.5) == 0
    assert knots_to_beaufort(12.0) == 4
    assert knots_to_beaufort(25.0) == 6
    assert knots_to_beaufort(30.0) == 7
    assert knots_to_beaufort(70.0) == 12

    assert degrees_to_compass(0.0) == "N"
    assert degrees_to_compass(225.0) == "SW"
    assert degrees_to_compass(359.0) == "N"
    assert angular_difference_deg(350.0, 10.0) == 20.0
    assert angular_difference_deg(45.0, 225.0) == 180.0


def test_uk_v1_bounds_locale_quantization_and_haversine() -> None:
    # Cowes (UK coastal) & Rutland Water (UK inland)
    assert is_within_uk_bounds(50.763, -1.300) is True
    assert is_within_uk_bounds(52.659, -0.640) is True
    # Outside UK V1 scope (Mediterranean / New York)
    assert is_within_uk_bounds(43.296, 5.369) is False
    assert is_within_uk_bounds(40.712, -74.006) is False

    assert quantize_locale_key(50.7634, -1.3012) == "50.76_-1.30"
    # Cowes to Portsmouth is ~13.5 km
    dist = haversine_km(50.7667, -1.3000, 50.8000, -1.1167)
    assert 12.0 <= dist <= 15.0
