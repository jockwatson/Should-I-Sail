"""Integration tests for ADMIRALTY UK Tidal API, Open-Meteo paired clients, and 24-hour cache."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from app.clients.admiralty import AdmiraltyTidalClient
from app.clients.environmental_service import EnvironmentalDataService, ForceRefreshCooldownError
from app.clients.open_meteo import OpenMeteoClient
from app.config import Settings
from app.domain.schemas import SailingLocation
from app.storage.firestore_repo import InMemoryRepository


def _mock_forecast_payload(base_iso: str = "2026-07-01T08:00") -> dict[str, object]:
    base = datetime.fromisoformat(base_iso).replace(tzinfo=UTC)
    times = [(base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(12)]
    return {
        "latitude": 50.76,
        "longitude": -1.30,
        "hourly": {
            "time": times,
            "temperature_2m": [17.0] * 12,
            "apparent_temperature": [16.0] * 12,
            "wind_speed_10m": [12.0] * 12,
            "wind_gusts_10m": [15.0] * 12,
            "wind_direction_10m": [225.0] * 12,
            "precipitation": [0.0] * 12,
            "precipitation_probability": [10.0] * 12,
            "weather_code": [1] * 12,
            "visibility": [20000.0] * 12,
            "pressure_msl": [1016.0] * 12,
            "is_day": [1] * 12,
        },
    }


def _mock_marine_payload(base_iso: str = "2026-07-01T08:00") -> dict[str, object]:
    base = datetime.fromisoformat(base_iso).replace(tzinfo=UTC)
    times = [(base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(12)]
    return {
        "latitude": 50.76,
        "longitude": -1.30,
        "hourly": {
            "time": times,
            "wave_height": [0.6] * 12,
            "wave_direction": [220.0] * 12,
            "wave_period": [5.0] * 12,
            "swell_wave_height": [0.3] * 12,
            "swell_wave_period": [7.0] * 12,
            "sea_surface_temperature": [15.5] * 12,
            "ocean_current_velocity": [1.852] * 12,  # 1.0 kn
            "ocean_current_direction": [45.0] * 12,
            "sea_level_height_msl": [0.5] * 12,
        },
    }


def _mock_tidal_events() -> list[dict[str, object]]:
    return [
        {
            "EventType": "LowWater",
            "DateTime": "2026-07-01T06:00:00Z",
            "Height": 1.1,
            "IsApproximateTime": False,
            "IsApproximateHeight": False,
            "Filtered": False,
        },
        {
            "EventType": "HighWater",
            "DateTime": "2026-07-01T12:15:00Z",
            "Height": 4.3,
            "IsApproximateTime": False,
            "IsApproximateHeight": False,
            "Filtered": False,
        },
    ]


@pytest.mark.asyncio
async def test_24h_cache_hit_avoids_duplicate_upstream_calls_and_enforces_header_auth() -> None:
    settings = Settings(
        admiralty_api_key="test-fake-subscription-key",
        upstream_max_retries=0,
    )
    repo = InMemoryRepository()

    with respx.mock(assert_all_called=True) as mock:
        wx_route = mock.get(settings.open_meteo_forecast_url).mock(
            return_value=httpx.Response(200, json=_mock_forecast_payload())
        )
        marine_route = mock.get(settings.open_meteo_marine_url).mock(
            return_value=httpx.Response(200, json=_mock_marine_payload())
        )
        tide_route = mock.get(
            f"{settings.admiralty_api_base_url}/api/V1/Stations/0060/TidalEvents"
        ).mock(return_value=httpx.Response(200, json=_mock_tidal_events()))

        service = EnvironmentalDataService(
            repo=repo,
            admiralty_client=AdmiraltyTidalClient(settings=settings),
            open_meteo_client=OpenMeteoClient(settings=settings),
            settings=settings,
        )
        cowes = SailingLocation(
            id="cowes",
            name="Cowes",
            latitude=50.763,
            longitude=-1.300,
            locale_key="50.76_-1.30",
            is_coastal=True,
            nearest_station_id="0060",
            nearest_station_name="Cowes",
            station_distance_km=0.4,
        )

        # First call -> cache miss (1 upstream call each)
        wx1, marine1, tides1, meta1 = await service.build_location_data(cowes)
        assert meta1.weather_cache_hit is False
        assert meta1.marine_cache_hit is False
        assert meta1.tide_cache_hit is False
        assert len(wx1) == 12
        assert marine1[0].ocean_current_velocity_kn == pytest.approx(1.0, abs=0.05)
        assert len(tides1) == 2

        # Verify ADMIRALTY key was sent in header (never in URL query string)
        tide_req = tide_route.calls.last.request
        assert tide_req.headers["Ocp-Apim-Subscription-Key"] == "test-fake-subscription-key"
        assert "subscription-key" not in str(tide_req.url)

        # Second call from a nearby sailor in the same quantized locale -> 0 upstream calls
        nearby_cowes = cowes.model_copy(update={"id": "east-cowes", "latitude": 50.764, "longitude": -1.298})
        _, _, _, meta2 = await service.build_location_data(nearby_cowes)
        assert meta2.weather_cache_hit is True
        assert meta2.marine_cache_hit is True
        assert meta2.tide_cache_hit is True
        assert wx_route.call_count == 1
        assert marine_route.call_count == 1
        assert tide_route.call_count == 1


@pytest.mark.asyncio
async def test_stale_cache_fallback_on_admiralty_429_and_cooldown_guard() -> None:
    settings = Settings(
        admiralty_api_key="test-fake-subscription-key",
        upstream_max_retries=0,
        force_refresh_cooldown_minutes=60,
    )
    repo = InMemoryRepository()

    with respx.mock() as mock:
        mock.get(
            f"{settings.admiralty_api_base_url}/api/V1/Stations/0060/TidalEvents"
        ).mock(
            side_effect=[
                httpx.Response(200, json=_mock_tidal_events()),
                httpx.Response(429, json={"message": "Too Many Requests"}),
            ]
        )

        service = EnvironmentalDataService(
            repo=repo,
            admiralty_client=AdmiraltyTidalClient(settings=settings),
            open_meteo_client=OpenMeteoClient(settings=settings),
            settings=settings,
        )

        first = await service.get_tidal_events("0060")
        assert first.cache_hit is False

        # Expire the cache entry artificially (still < 48h old so usable as stale fallback)
        entry = await repo.get_cache("cache_tides", "0060")
        assert entry is not None
        expired = entry.model_copy(
            update={
                "fetched_at": datetime.now(UTC) - timedelta(hours=25),
                "expires_at": datetime.now(UTC) - timedelta(hours=1),
            }
        )
        await repo.set_cache("cache_tides", expired)

        fallback = await service.get_tidal_events("0060")
        assert fallback.stale_fallback is True
        assert fallback.cache_hit is True
        assert len(fallback.events) == 2

        # Force refresh sets cooldown; immediate repeat raises ForceRefreshCooldownError
        fresh_entry = entry.model_copy(
            update={"last_force_refresh_at": datetime.now(UTC)}
        )
        await repo.set_cache("cache_tides", fresh_entry)
        with pytest.raises(ForceRefreshCooldownError):
            await service.get_tidal_events("0060", force_refresh=True)


@pytest.mark.asyncio
async def test_uk_station_resolution_distinguishes_coastal_vs_inland_and_rejects_non_uk() -> None:
    service = EnvironmentalDataService(repo=InMemoryRepository())

    cowes_match = await service.resolve_uk_station(50.763, -1.300)
    assert cowes_match is not None
    station, dist_km = cowes_match
    assert station.station_id == "0060"
    assert dist_km < 5.0

    # Rutland Water is >30 km inland -> returns None cleanly
    rutland_match = await service.resolve_uk_station(52.659, -0.640)
    assert rutland_match is None

    # Marseille (non-UK) raises UK V1 scope error
    with pytest.raises(ValueError, match="LOCATION_OUTSIDE_UK_V1_SCOPE"):
        await service.resolve_uk_station(43.296, 5.369)
