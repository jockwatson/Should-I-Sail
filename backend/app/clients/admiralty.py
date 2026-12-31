"""ADMIRALTY UK Tidal API (Discovery V1) asynchronous client & nearest-station resolver.

Conforms to the OpenAPI 3.0.1 specification (uk-tidal-api.yaml):
- Base URL: https://admiraltyapi.azure-api.net/uktidalapi
- Auth: Ocp-Apim-Subscription-Key header (loaded strictly from Secret Manager / env)
- Endpoints:
    * GET /api/V1/Stations
    * GET /api/V1/Stations/{stationId}/TidalEvents?duration=7
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.domain.schemas import TidalEvent, TidalStationInfo
from app.domain.units import haversine_km, is_within_uk_bounds

# Representative seed subset of real UKHO ADMIRALTY tidal stations used if the live
# /api/V1/Stations catalog cannot be queried (e.g. offline tests or missing key).
SEED_UK_TIDAL_STATIONS: tuple[TidalStationInfo, ...] = (
    TidalStationInfo(station_id="0060", name="Cowes", country="England", latitude=50.7667, longitude=-1.3000),
    TidalStationInfo(station_id="0065", name="Portsmouth", country="England", latitude=50.8000, longitude=-1.1167),
    TidalStationInfo(station_id="0062", name="Southampton", country="England", latitude=50.9000, longitude=-1.4000),
    TidalStationInfo(station_id="0054", name="Poole (Entrance)", country="England", latitude=50.6833, longitude=-1.9500),
    TidalStationInfo(station_id="0048", name="Weymouth", country="England", latitude=50.6167, longitude=-2.4500),
    TidalStationInfo(station_id="0014", name="Devonport (Plymouth)", country="England", latitude=50.3667, longitude=-4.1833),
    TidalStationInfo(station_id="0005", name="Falmouth", country="England", latitude=50.1500, longitude=-5.0500),
    TidalStationInfo(station_id="0081", name="Brighton Marina", country="England", latitude=50.8167, longitude=-0.1000),
    TidalStationInfo(station_id="0089", name="Dover", country="England", latitude=51.1167, longitude=1.3167),
    TidalStationInfo(station_id="0132", name="Harwich", country="England", latitude=51.9500, longitude=1.2833),
    TidalStationInfo(station_id="0532", name="Milford Haven", country="Wales", latitude=51.7000, longitude=-5.0500),
    TidalStationInfo(station_id="0471", name="Holyhead", country="Wales", latitude=53.3167, longitude=-4.6167),
    TidalStationInfo(station_id="0451", name="Liverpool (Gladstone Dock)", country="England", latitude=53.4500, longitude=-3.0167),
    TidalStationInfo(station_id="0409", name="Millport (Largs / Clyde)", country="Scotland", latitude=55.7500, longitude=-4.9000),
    TidalStationInfo(station_id="0387", name="Oban", country="Scotland", latitude=56.4167, longitude=-5.4833),
    TidalStationInfo(station_id="0231", name="Aberdeen", country="Scotland", latitude=57.1500, longitude=-2.0833),
    TidalStationInfo(station_id="0226", name="Leith (Edinburgh)", country="Scotland", latitude=55.9833, longitude=-3.1833),
    TidalStationInfo(station_id="0617", name="Belfast", country="Northern Ireland", latitude=54.6000, longitude=-5.9167),
    TidalStationInfo(station_id="0616", name="Bangor (NI)", country="Northern Ireland", latitude=54.6667, longitude=-5.6667),
)


class AdmiraltyApiError(Exception):
    """Raised when the ADMIRALTY UK Tidal API returns an error or times out."""

    def __init__(self, status_code: int | None, error_code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.retryable = retryable


def find_nearest_station(
    latitude: float,
    longitude: float,
    stations: list[TidalStationInfo],
    max_distance_km: float = 30.0,
) -> tuple[TidalStationInfo, float] | None:
    """Find the closest UKHO tidal station within ``max_distance_km`` using Haversine distance."""
    if not is_within_uk_bounds(latitude, longitude):
        raise ValueError("LOCATION_OUTSIDE_UK_V1_SCOPE")

    best_station: TidalStationInfo | None = None
    best_dist = float("inf")
    for station in stations:
        dist = haversine_km(latitude, longitude, station.latitude, station.longitude)
        if dist < best_dist:
            best_dist = dist
            best_station = station

    if best_station is not None and best_dist <= max_distance_km:
        return best_station, round(best_dist, 2)
    return None


class AdmiraltyTidalClient:
    """Async HTTP client for the ADMIRALTY UK Tidal API Discovery V1."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._external_client = http_client

    def _headers(self) -> dict[str, str]:
        api_key = self._settings.get_admiralty_api_key()
        if not api_key:
            raise AdmiraltyApiError(
                status_code=401,
                error_code="ADMIRALTY_KEY_MISSING",
                message="ADMIRALTY UK Tidal API key is not configured in Secret Manager or environment.",
                retryable=False,
            )
        return {
            "Ocp-Apim-Subscription-Key": api_key,
            "Accept": "application/json",
        }

    async def _request_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self._settings.admiralty_api_base_url.rstrip('/')}{path}"
        headers = self._headers()
        max_retries = self._settings.upstream_max_retries
        timeout = self._settings.upstream_timeout_seconds

        async def _execute(client: httpx.AsyncClient) -> Any:
            last_exc: Exception | None = None
            for attempt in range(max_retries + 1):
                try:
                    resp = await client.get(url, headers=headers, params=params, timeout=timeout)
                except httpx.TimeoutException as exc:
                    last_exc = exc
                    if attempt < max_retries:
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                    raise AdmiraltyApiError(
                        status_code=None,
                        error_code="ADMIRALTY_TIMEOUT",
                        message="ADMIRALTY UK Tidal API timed out.",
                        retryable=True,
                    ) from exc
                except httpx.HTTPError as exc:
                    last_exc = exc
                    if attempt < max_retries:
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                    raise AdmiraltyApiError(
                        status_code=None,
                        error_code="ADMIRALTY_NETWORK_ERROR",
                        message=f"ADMIRALTY UK Tidal API network error: {exc}",
                        retryable=True,
                    ) from exc

                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue

                code_map = {
                    400: ("ADMIRALTY_BAD_REQUEST", "Invalid stationId or duration (must be 1..7).", False),
                    401: ("ADMIRALTY_UNAUTHORIZED", "Invalid or unauthorized ADMIRALTY subscription key.", False),
                    403: ("ADMIRALTY_QUOTA_EXCEEDED", "ADMIRALTY UK Tidal API quota exceeded.", False),
                    404: ("ADMIRALTY_STATION_NOT_FOUND", "Requested ADMIRALTY station ID not found.", False),
                    429: ("ADMIRALTY_RATE_LIMITED", "ADMIRALTY UK Tidal API rate limit hit.", True),
                }
                err_code, msg, retryable = code_map.get(
                    resp.status_code,
                    ("ADMIRALTY_SERVER_ERROR", f"ADMIRALTY API HTTP {resp.status_code}", True),
                )
                raise AdmiraltyApiError(resp.status_code, err_code, msg, retryable=retryable)

            raise AdmiraltyApiError(
                None,
                "ADMIRALTY_UNKNOWN_ERROR",
                f"Failed to call ADMIRALTY API: {last_exc}",
                retryable=True,
            )

        if self._external_client is not None:
            return await _execute(self._external_client)
        async with httpx.AsyncClient() as client:
            return await _execute(client)

    async def fetch_all_stations(self) -> list[TidalStationInfo]:
        """Fetch all 607 UK tidal stations from ``GET /api/V1/Stations``."""
        payload = await self._request_json("/api/V1/Stations")
        features = payload.get("features", []) if isinstance(payload, dict) else []
        stations: list[TidalStationInfo] = []
        for feat in features:
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            station_id = str(props.get("Id") or feat.get("id") or "").strip()
            name = str(props.get("Name") or "").strip()
            if not station_id or not name:
                continue
            stations.append(
                TidalStationInfo(
                    station_id=station_id,
                    name=name,
                    country=str(props.get("Country") or "United Kingdom"),
                    latitude=lat,
                    longitude=lon,
                    continuous_heights_available=bool(
                        props.get("ContinuousHeightsAvailable", False)
                    ),
                    footnote=props.get("Footnote"),
                )
            )
        return stations

    async def fetch_tidal_events(self, station_id: str, duration_days: int = 7) -> list[TidalEvent]:
        """Fetch HighWater and LowWater predictions for ``station_id`` (1..7 days)."""
        if not 1 <= duration_days <= 7:
            raise AdmiraltyApiError(
                status_code=400,
                error_code="ADMIRALTY_BAD_REQUEST",
                message="ADMIRALTY duration parameter must be between 1 and 7 days inclusive.",
                retryable=False,
            )
        raw_events = await self._request_json(
            f"/api/V1/Stations/{station_id}/TidalEvents",
            params={"duration": duration_days},
        )
        events: list[TidalEvent] = []
        for item in raw_events if isinstance(raw_events, list) else []:
            event_type = item.get("EventType")
            dt_str = item.get("DateTime")
            if event_type not in ("HighWater", "LowWater") or not dt_str:
                continue
            dt = datetime.fromisoformat(str(dt_str).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            height_raw = item.get("Height")
            events.append(
                TidalEvent(
                    event_type=event_type,
                    date_time=dt.astimezone(UTC),
                    height_m=float(height_raw) if height_raw is not None else None,
                    is_approximate_time=bool(item.get("IsApproximateTime", False)),
                    is_approximate_height=bool(item.get("IsApproximateHeight", False)),
                    filtered=bool(item.get("Filtered", False)),
                )
            )
        return sorted(events, key=lambda e: e.date_time)
