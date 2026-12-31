"""Cache-aside environmental data service coordinating 24-hour Firestore cache + UK APIs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.clients.admiralty import (
    SEED_UK_TIDAL_STATIONS,
    AdmiraltyApiError,
    AdmiraltyTidalClient,
    find_nearest_station,
)
from app.clients.open_meteo import OpenMeteoApiError, OpenMeteoClient
from app.config import Settings, get_settings
from app.domain.schemas import (
    CacheMetadata,
    HourlyMarinePoint,
    HourlyWeatherPoint,
    SailingLocation,
    TidalEvent,
    TidalStationInfo,
)
from app.domain.units import is_within_uk_bounds, quantize_locale_key
from app.storage.firestore_repo import (
    CacheEntry,
    SailingRepository,
    deserialize_marine,
    deserialize_tides,
    deserialize_weather,
    get_repository,
    serialize_marine,
    serialize_tides,
    serialize_weather,
)


@dataclass
class WeatherMarineFetchResult:
    """Result bundle from 24-hour cached Open-Meteo Forecast + Marine lookup."""

    hourly_weather: list[HourlyWeatherPoint]
    hourly_marine: list[HourlyMarinePoint]
    is_marine_available: bool
    weather_cache_hit: bool
    marine_cache_hit: bool | None
    weather_fetched_at: datetime
    stale_fallback: bool = False
    notes: list[str] | None = None


@dataclass
class TideFetchResult:
    """Result bundle from 24-hour cached ADMIRALTY UK Tidal API lookup."""

    station_id: str
    events: list[TidalEvent]
    cache_hit: bool
    fetched_at: datetime
    stale_fallback: bool = False
    notes: list[str] | None = None


class ForceRefreshCooldownError(Exception):
    """Raised when a user requests force_refresh before the per-locale cooldown expires."""

    def __init__(self, retry_after_minutes: int) -> None:
        super().__init__(f"Force refresh cooldown active; try again in {retry_after_minutes} minutes.")
        self.retry_after_minutes = retry_after_minutes


class EnvironmentalDataService:
    """Coordinates 24-hour shared locale/station caching across Open-Meteo and ADMIRALTY."""

    def __init__(
        self,
        repo: SailingRepository | None = None,
        admiralty_client: AdmiraltyTidalClient | None = None,
        open_meteo_client: OpenMeteoClient | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._repo = repo or get_repository(self._settings)
        self._admiralty = admiralty_client or AdmiraltyTidalClient(self._settings)
        self._open_meteo = open_meteo_client or OpenMeteoClient(self._settings)

    def _check_cooldown(self, entry: CacheEntry | None, now: datetime) -> None:
        if entry is None or entry.last_force_refresh_at is None:
            return
        cooldown = timedelta(minutes=self._settings.force_refresh_cooldown_minutes)
        elapsed = now - entry.last_force_refresh_at
        if elapsed < cooldown:
            remaining = int(((cooldown - elapsed).total_seconds() + 59) // 60)
            raise ForceRefreshCooldownError(max(1, remaining))

    async def get_uk_stations(self) -> list[TidalStationInfo]:
        """Return cached 607 UKHO stations, refreshing live catalog or falling back to seed list."""
        cached = await self._repo.get_tidal_stations_catalog()
        if cached:
            return cached
        try:
            stations = await self._admiralty.fetch_all_stations()
            if stations:
                await self._repo.save_tidal_stations_catalog(stations)
                return stations
        except AdmiraltyApiError:
            pass
        return list(SEED_UK_TIDAL_STATIONS)

    async def resolve_uk_station(
        self,
        latitude: float,
        longitude: float,
        max_distance_km: float | None = None,
    ) -> tuple[TidalStationInfo, float] | None:
        """Resolve the nearest UKHO ADMIRALTY station within ``max_distance_km``."""
        if not is_within_uk_bounds(latitude, longitude):
            raise ValueError("LOCATION_OUTSIDE_UK_V1_SCOPE")
        stations = await self.get_uk_stations()
        threshold = max_distance_km or self._settings.coastal_station_max_distance_km
        return find_nearest_station(latitude, longitude, stations, max_distance_km=threshold)

    async def get_weather_and_marine(
        self,
        latitude: float,
        longitude: float,
        is_coastal: bool,
        force_refresh: bool = False,
    ) -> WeatherMarineFetchResult:
        """Fetch weather (and marine if coastal) using 24-hour locale-bucketed Firestore cache."""
        if not is_within_uk_bounds(latitude, longitude):
            raise OpenMeteoApiError(
                "LOCATION_OUTSIDE_UK_V1_SCOPE",
                "V1 covers UK coastal and inland sailing venues only.",
                retryable=False,
            )

        now = datetime.now(UTC)
        locale_key = quantize_locale_key(latitude, longitude)
        ttl = timedelta(hours=self._settings.cache_ttl_hours)
        notes: list[str] = []
        stale_fallback = False

        # 1. Weather Forecast (always required for both coastal and inland UK venues)
        wx_entry = await self._repo.get_cache("cache_weather", locale_key)
        if force_refresh:
            self._check_cooldown(wx_entry, now)

        if wx_entry is not None and wx_entry.is_fresh(now) and not force_refresh:
            hourly_weather = deserialize_weather(wx_entry.payload)
            weather_cache_hit = True
            weather_fetched_at = wx_entry.fetched_at
        else:
            try:
                hourly_weather = await self._open_meteo.fetch_weather_forecast(latitude, longitude)
                weather_cache_hit = False
                weather_fetched_at = now
                await self._repo.set_cache(
                    "cache_weather",
                    CacheEntry(
                        key=locale_key,
                        fetched_at=now,
                        expires_at=now + ttl,
                        last_force_refresh_at=now if force_refresh else (
                            wx_entry.last_force_refresh_at if wx_entry else None
                        ),
                        payload=serialize_weather(hourly_weather),
                    ),
                )
            except OpenMeteoApiError:
                if wx_entry is not None and wx_entry.is_usable_stale(
                    self._settings.stale_fallback_max_hours, now
                ):
                    hourly_weather = deserialize_weather(wx_entry.payload)
                    weather_cache_hit = True
                    weather_fetched_at = wx_entry.fetched_at
                    stale_fallback = True
                    notes.append("Open-Meteo forecast unreachable; serving stale cached forecast (<48h).")
                else:
                    raise

        # 2. Marine Weather (only for coastal venues)
        hourly_marine: list[HourlyMarinePoint] = []
        is_marine_available = False
        marine_cache_hit: bool | None = None

        if is_coastal:
            m_entry = await self._repo.get_cache("cache_marine", locale_key)
            if m_entry is not None and m_entry.is_fresh(now) and not force_refresh:
                is_marine_available, hourly_marine = deserialize_marine(m_entry.payload)
                marine_cache_hit = True
            else:
                try:
                    is_marine_available, hourly_marine = await self._open_meteo.fetch_marine_forecast(
                        latitude, longitude
                    )
                    marine_cache_hit = False
                    await self._repo.set_cache(
                        "cache_marine",
                        CacheEntry(
                            key=locale_key,
                            fetched_at=now,
                            expires_at=now + ttl,
                            last_force_refresh_at=now if force_refresh else (
                                m_entry.last_force_refresh_at if m_entry else None
                            ),
                            payload=serialize_marine(is_marine_available, hourly_marine),
                        ),
                    )
                except OpenMeteoApiError:
                    if m_entry is not None and m_entry.is_usable_stale(
                        self._settings.stale_fallback_max_hours, now
                    ):
                        is_marine_available, hourly_marine = deserialize_marine(m_entry.payload)
                        marine_cache_hit = True
                        stale_fallback = True
                        notes.append("Open-Meteo marine API unreachable; serving stale cached sea state.")
                    else:
                        notes.append("Open-Meteo marine sea state temporarily unavailable; wave scoring omitted.")

        return WeatherMarineFetchResult(
            hourly_weather=hourly_weather,
            hourly_marine=hourly_marine,
            is_marine_available=is_marine_available,
            weather_cache_hit=weather_cache_hit,
            marine_cache_hit=marine_cache_hit,
            weather_fetched_at=weather_fetched_at,
            stale_fallback=stale_fallback,
            notes=notes,
        )

    async def get_tidal_events(
        self,
        station_id: str,
        duration_days: int = 7,
        force_refresh: bool = False,
    ) -> TideFetchResult:
        """Fetch 7-day UKHO ADMIRALTY High/Low Water events using 24-hour station Firestore cache."""
        now = datetime.now(UTC)
        ttl = timedelta(hours=self._settings.cache_ttl_hours)
        notes: list[str] = []

        t_entry = await self._repo.get_cache("cache_tides", station_id)
        if force_refresh:
            self._check_cooldown(t_entry, now)

        if t_entry is not None and t_entry.is_fresh(now) and not force_refresh:
            return TideFetchResult(
                station_id=station_id,
                events=deserialize_tides(t_entry.payload),
                cache_hit=True,
                fetched_at=t_entry.fetched_at,
                notes=notes,
            )

        try:
            # Always request 7 days so the 24-hour cache satisfies any session lookup within the week
            events = await self._admiralty.fetch_tidal_events(station_id, duration_days=max(duration_days, 7))
            await self._repo.set_cache(
                "cache_tides",
                CacheEntry(
                    key=station_id,
                    fetched_at=now,
                    expires_at=now + ttl,
                    last_force_refresh_at=now if force_refresh else (
                        t_entry.last_force_refresh_at if t_entry else None
                    ),
                    payload=serialize_tides(events),
                ),
            )
            return TideFetchResult(
                station_id=station_id,
                events=events,
                cache_hit=False,
                fetched_at=now,
                notes=notes,
            )
        except AdmiraltyApiError as exc:
            if t_entry is not None and t_entry.is_usable_stale(
                self._settings.stale_fallback_max_hours, now
            ):
                notes.append(
                    f"ADMIRALTY Tidal API unavailable ({exc.error_code}); serving stale cached tides (<48h)."
                )
                return TideFetchResult(
                    station_id=station_id,
                    events=deserialize_tides(t_entry.payload),
                    cache_hit=True,
                    fetched_at=t_entry.fetched_at,
                    stale_fallback=True,
                    notes=notes,
                )
            raise

    async def build_location_data(
        self,
        location: SailingLocation,
        force_refresh: bool = False,
    ) -> tuple[list[HourlyWeatherPoint], list[HourlyMarinePoint], list[TidalEvent], CacheMetadata]:
        """Fetch combined cached weather, marine, and tidal inputs for a saved UK location."""
        wx_res = await self.get_weather_and_marine(
            latitude=location.latitude,
            longitude=location.longitude,
            is_coastal=location.is_coastal,
            force_refresh=force_refresh,
        )
        notes = list(wx_res.notes or [])
        stale = wx_res.stale_fallback
        tidal_events: list[TidalEvent] = []
        tide_cache_hit: bool | None = None
        tide_fetched_at: datetime | None = None

        if location.is_coastal and location.nearest_station_id:
            try:
                tide_res = await self.get_tidal_events(
                    station_id=location.nearest_station_id,
                    force_refresh=force_refresh,
                )
                tidal_events = tide_res.events
                tide_cache_hit = tide_res.cache_hit
                tide_fetched_at = tide_res.fetched_at
                stale = stale or tide_res.stale_fallback
                notes.extend(tide_res.notes or [])
            except AdmiraltyApiError as exc:
                stale = True
                notes.append(
                    f"ADMIRALTY Tidal API unavailable ({exc.error_code}); "
                    "falling back to modelled Open-Meteo sea level where available (not for navigation)."
                )

        meta = CacheMetadata(
            weather_cache_hit=wx_res.weather_cache_hit,
            marine_cache_hit=wx_res.marine_cache_hit,
            tide_cache_hit=tide_cache_hit,
            weather_fetched_at=wx_res.weather_fetched_at,
            tide_fetched_at=tide_fetched_at,
            stale_fallback=stale,
            data_degraded_notes=notes,
        )
        return wx_res.hourly_weather, wx_res.hourly_marine, tidal_events, meta
