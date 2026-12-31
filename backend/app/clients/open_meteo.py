"""Open-Meteo Weather Forecast, Marine Weather, and UK Geocoding async client.

Pairs:
1. Open-Meteo Weather Forecast API (UKMO UK 2 km high-res across UK) for wind, gusts,
   air/apparent temperature, precipitation, visibility, WMO weather codes, and daylight.
2. Open-Meteo Marine Weather API (cell_selection=sea) for coastal wave height, swell,
   sea surface temperature, ocean currents, and modelled sea level.
3. Open-Meteo Geocoding API filtered to GB for UK V1 sailing venues, augmented by
   curated popular UK coastal and inland sailing spots.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.domain.schemas import (
    HourlyMarinePoint,
    HourlyWeatherPoint,
    LocaleSearchResult,
)
from app.domain.units import KN_TO_KMH, is_within_uk_bounds

CURATED_UK_VENUES: tuple[LocaleSearchResult, ...] = (
    LocaleSearchResult(
        name="Cowes (The Solent)",
        region="Isle of Wight",
        latitude=50.763,
        longitude=-1.300,
        estimated_coastal=True,
        curated=True,
    ),
    LocaleSearchResult(
        name="Poole Harbour",
        region="Dorset",
        latitude=50.694,
        longitude=-1.965,
        estimated_coastal=True,
        curated=True,
    ),
    LocaleSearchResult(
        name="Plymouth Sound",
        region="Devon",
        latitude=50.351,
        longitude=-4.142,
        estimated_coastal=True,
        curated=True,
    ),
    LocaleSearchResult(
        name="Falmouth Bay",
        region="Cornwall",
        latitude=50.149,
        longitude=-5.043,
        estimated_coastal=True,
        curated=True,
    ),
    LocaleSearchResult(
        name="Weymouth & Portland",
        region="Dorset",
        latitude=50.595,
        longitude=-2.441,
        estimated_coastal=True,
        curated=True,
    ),
    LocaleSearchResult(
        name="Largs (Firth of Clyde)",
        region="North Ayrshire",
        latitude=55.792,
        longitude=-4.872,
        estimated_coastal=True,
        curated=True,
    ),
    LocaleSearchResult(
        name="Rutland Water",
        region="Rutland (Inland)",
        latitude=52.659,
        longitude=-0.640,
        estimated_coastal=False,
        curated=True,
    ),
    LocaleSearchResult(
        name="Grafham Water",
        region="Cambridgeshire (Inland)",
        latitude=52.297,
        longitude=-0.312,
        estimated_coastal=False,
        curated=True,
    ),
    LocaleSearchResult(
        name="Lake Windermere",
        region="Cumbria (Inland)",
        latitude=54.357,
        longitude=-2.936,
        estimated_coastal=False,
        curated=True,
    ),
    LocaleSearchResult(
        name="Bala Lake (Llyn Tegid)",
        region="Gwynedd (Inland)",
        latitude=52.893,
        longitude=-3.621,
        estimated_coastal=False,
        curated=True,
    ),
)

_FORECAST_HOURLY_VARS = (
    "temperature_2m,apparent_temperature,wind_speed_10m,wind_gusts_10m,"
    "wind_direction_10m,precipitation,precipitation_probability,"
    "weather_code,visibility,pressure_msl,is_day"
)

_MARINE_HOURLY_VARS = (
    "wave_height,wave_direction,wave_period,swell_wave_height,swell_wave_period,"
    "sea_surface_temperature,ocean_current_velocity,ocean_current_direction,"
    "sea_level_height_msl"
)


class OpenMeteoApiError(Exception):
    """Raised when an Open-Meteo endpoint fails after retries."""

    def __init__(self, error_code: str, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.retryable = retryable


def _parse_iso_utc(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _safe_float(arr: list[Any] | None, idx: int, default: float | None = None) -> float | None:
    if arr is None or idx >= len(arr) or arr[idx] is None:
        return default
    return float(arr[idx])


class OpenMeteoClient:
    """Async client for Open-Meteo Forecast, Marine Weather, and UK Geocoding APIs."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._external_client = http_client

    async def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        max_retries = self._settings.upstream_max_retries
        timeout = self._settings.upstream_timeout_seconds

        async def _execute(client: httpx.AsyncClient) -> dict[str, Any]:
            for attempt in range(max_retries + 1):
                try:
                    resp = await client.get(url, params=params, timeout=timeout)
                except (httpx.TimeoutException, httpx.HTTPError) as exc:
                    if attempt < max_retries:
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                    raise OpenMeteoApiError(
                        "OPEN_METEO_NETWORK_ERROR",
                        f"Open-Meteo request failed: {exc}",
                        retryable=True,
                    ) from exc

                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("error"):
                        raise OpenMeteoApiError(
                            "OPEN_METEO_BAD_REQUEST",
                            str(data.get("reason", "Invalid Open-Meteo query")),
                            retryable=False,
                        )
                    return dict(data) if isinstance(data, dict) else {}

                if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue

                raise OpenMeteoApiError(
                    f"OPEN_METEO_HTTP_{resp.status_code}",
                    f"Open-Meteo returned HTTP {resp.status_code}",
                    retryable=resp.status_code in (429, 500, 502, 503, 504),
                )
            raise OpenMeteoApiError("OPEN_METEO_FAILED", "Open-Meteo retries exhausted.", retryable=True)

        if self._external_client is not None:
            return await _execute(self._external_client)
        async with httpx.AsyncClient() as client:
            return await _execute(client)

    async def fetch_weather_forecast(
        self,
        latitude: float,
        longitude: float,
        forecast_days: int = 7,
    ) -> list[HourlyWeatherPoint]:
        """Fetch 7-day canonical hourly weather (knots, °C, km, UTC) from Open-Meteo Forecast API."""
        if not is_within_uk_bounds(latitude, longitude):
            raise OpenMeteoApiError(
                "LOCATION_OUTSIDE_UK_V1_SCOPE",
                "Coordinates are outside V1 UK sailing bounds.",
                retryable=False,
            )

        data = await self._get_json(
            self._settings.open_meteo_forecast_url,
            params={
                "latitude": round(latitude, 4),
                "longitude": round(longitude, 4),
                "hourly": _FORECAST_HOURLY_VARS,
                "daily": "sunrise,sunset",
                "wind_speed_unit": "kn",
                "temperature_unit": "celsius",
                "timezone": "UTC",
                "forecast_days": max(1, min(forecast_days, 7)),
            },
        )
        hourly = data.get("hourly") or {}
        times = hourly.get("time") or []
        points: list[HourlyWeatherPoint] = []
        for idx, t_str in enumerate(times):
            vis_m = _safe_float(hourly.get("visibility"), idx, 20000.0) or 20000.0
            is_day_val = _safe_float(hourly.get("is_day"), idx, 1.0)
            points.append(
                HourlyWeatherPoint(
                    time_utc=_parse_iso_utc(str(t_str)),
                    temperature_2m_c=_safe_float(hourly.get("temperature_2m"), idx, 12.0) or 12.0,
                    apparent_temperature_c=_safe_float(hourly.get("apparent_temperature"), idx, 11.0) or 11.0,
                    wind_speed_10m_kn=_safe_float(hourly.get("wind_speed_10m"), idx, 0.0) or 0.0,
                    wind_gusts_10m_kn=_safe_float(hourly.get("wind_gusts_10m"), idx, 0.0) or 0.0,
                    wind_direction_10m_deg=_safe_float(hourly.get("wind_direction_10m"), idx, 0.0) or 0.0,
                    precipitation_mm=_safe_float(hourly.get("precipitation"), idx, 0.0) or 0.0,
                    precipitation_probability_pct=_safe_float(hourly.get("precipitation_probability"), idx, 0.0) or 0.0,
                    weather_code=int(_safe_float(hourly.get("weather_code"), idx, 0.0) or 0),
                    visibility_km=round(vis_m / 1000.0, 2),
                    pressure_msl_hpa=_safe_float(hourly.get("pressure_msl"), idx, 1013.0) or 1013.0,
                    is_day=bool(is_day_val is None or is_day_val >= 0.5),
                )
            )
        return points

    async def fetch_marine_forecast(
        self,
        latitude: float,
        longitude: float,
        forecast_days: int = 7,
    ) -> tuple[bool, list[HourlyMarinePoint]]:
        """Fetch 7-day canonical hourly marine forecast; returns ``(is_marine_available, points)``."""
        if not is_within_uk_bounds(latitude, longitude):
            raise OpenMeteoApiError(
                "LOCATION_OUTSIDE_UK_V1_SCOPE",
                "Coordinates are outside V1 UK sailing bounds.",
                retryable=False,
            )

        data = await self._get_json(
            self._settings.open_meteo_marine_url,
            params={
                "latitude": round(latitude, 4),
                "longitude": round(longitude, 4),
                "hourly": _MARINE_HOURLY_VARS,
                "cell_selection": "sea",
                "length_unit": "metric",
                "timezone": "UTC",
                "forecast_days": max(1, min(forecast_days, 7)),
            },
        )
        hourly = data.get("hourly") or {}
        times = hourly.get("time") or []
        points: list[HourlyMarinePoint] = []
        has_any_marine_value = False

        for idx, t_str in enumerate(times):
            wave_h = _safe_float(hourly.get("wave_height"), idx)
            sst = _safe_float(hourly.get("sea_surface_temperature"), idx)
            curr_kmh = _safe_float(hourly.get("ocean_current_velocity"), idx)
            sea_lvl = _safe_float(hourly.get("sea_level_height_msl"), idx)
            if any(v is not None for v in (wave_h, sst, curr_kmh, sea_lvl)):
                has_any_marine_value = True

            points.append(
                HourlyMarinePoint(
                    time_utc=_parse_iso_utc(str(t_str)),
                    wave_height_m=wave_h,
                    wave_direction_deg=_safe_float(hourly.get("wave_direction"), idx),
                    wave_period_s=_safe_float(hourly.get("wave_period"), idx),
                    swell_wave_height_m=_safe_float(hourly.get("swell_wave_height"), idx),
                    swell_wave_period_s=_safe_float(hourly.get("swell_wave_period"), idx),
                    sea_surface_temperature_c=sst,
                    # Open-Meteo marine current velocity defaults to km/h; normalize to canonical knots
                    ocean_current_velocity_kn=(
                        round(curr_kmh / KN_TO_KMH, 2) if curr_kmh is not None else None
                    ),
                    ocean_current_direction_deg=_safe_float(hourly.get("ocean_current_direction"), idx),
                    sea_level_height_msl_m=sea_lvl,
                )
            )
        return has_any_marine_value, (points if has_any_marine_value else [])

    async def search_uk_locales(self, query: str, limit: int = 8) -> list[LocaleSearchResult]:
        """Search UK sailing venues by combining curated quick-picks with Open-Meteo Geocoding (GB)."""
        cleaned = query.strip().lower()
        results: list[LocaleSearchResult] = [
            v
            for v in CURATED_UK_VENUES
            if not cleaned or cleaned in v.name.lower() or cleaned in v.region.lower()
        ]
        if not cleaned:
            return results[:limit]

        try:
            data = await self._get_json(
                self._settings.open_meteo_geocoding_url,
                params={
                    "name": query.strip(),
                    "countryCode": "GB",
                    "count": max(1, min(limit, 10)),
                    "language": "en",
                    "format": "json",
                },
            )
            seen_names = {r.name.lower() for r in results}
            for item in data.get("results") or []:
                lat = float(item["latitude"])
                lon = float(item["longitude"])
                if not is_within_uk_bounds(lat, lon):
                    continue
                name = str(item.get("name", "")).strip()
                if not name or name.lower() in seen_names:
                    continue
                seen_names.add(name.lower())
                region = str(item.get("admin2") or item.get("admin1") or "United Kingdom")
                results.append(
                    LocaleSearchResult(
                        name=name,
                        region=region,
                        country_code="GB",
                        latitude=round(lat, 4),
                        longitude=round(lon, 4),
                        timezone=str(item.get("timezone") or "Europe/London"),
                        estimated_coastal=True,
                        curated=False,
                    )
                )
        except OpenMeteoApiError:
            # Gracefully serve curated UK matches even if geocoding is transiently unreachable
            pass

        return results[:limit]
