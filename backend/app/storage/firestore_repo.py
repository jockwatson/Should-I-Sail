"""Cloud Firestore repository & local in-memory twin for profiles, locations, memories, and 24h cache.

Collections:
- users/{uid}
- users/{uid}/locations/{locationId}
- users/{uid}/memories/{memoryId}
- tidal_stations/{stationId}          (30-day catalog cache)
- cache_tides/{stationId}             (24-hour TTL cache)
- cache_weather/{localeKey}           (24-hour TTL cache)
- cache_marine/{localeKey}            (24-hour TTL cache)
"""

from __future__ import annotations

import math
import uuid
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.domain.schemas import (
    HourlyMarinePoint,
    HourlyWeatherPoint,
    SailingLocation,
    TidalEvent,
    TidalStationInfo,
    UserProfile,
)


class CacheEntry(BaseModel):
    """Typed cache envelope stored in Cloud Firestore with 24-hour TTL expiration."""

    key: str
    fetched_at: datetime
    expires_at: datetime
    last_force_refresh_at: datetime | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def is_fresh(self, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        return current < self.expires_at

    def is_usable_stale(self, max_stale_hours: int = 48, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        return current <= (self.fetched_at + timedelta(hours=max_stale_hours))


class SailingMemoryRecord(BaseModel):
    """PII-scrubbed long-term sailing preference memory with optional embedding vector."""

    memory_id: str
    uid: str
    summary: str
    tags: list[str] = Field(default_factory=list)
    embedding: list[float] = Field(default_factory=list)
    created_at: datetime


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class SailingRepository(ABC):
    """Abstract persistence contract implemented by Cloud Firestore and InMemoryRepository."""

    @abstractmethod
    async def get_profile(self, uid: str) -> UserProfile | None: ...

    @abstractmethod
    async def save_profile(self, profile: UserProfile) -> UserProfile: ...

    @abstractmethod
    async def list_locations(self, uid: str) -> list[SailingLocation]: ...

    @abstractmethod
    async def get_location(self, uid: str, location_id: str) -> SailingLocation | None: ...

    @abstractmethod
    async def save_location(self, uid: str, location: SailingLocation) -> SailingLocation: ...

    @abstractmethod
    async def delete_location(self, uid: str, location_id: str) -> bool: ...

    @abstractmethod
    async def get_cache(self, collection: str, key: str) -> CacheEntry | None: ...

    @abstractmethod
    async def set_cache(self, collection: str, entry: CacheEntry) -> None: ...

    @abstractmethod
    async def get_tidal_stations_catalog(self) -> list[TidalStationInfo]: ...

    @abstractmethod
    async def save_tidal_stations_catalog(self, stations: list[TidalStationInfo]) -> None: ...

    @abstractmethod
    async def save_memory(self, record: SailingMemoryRecord) -> SailingMemoryRecord: ...

    @abstractmethod
    async def search_memories(
        self,
        uid: str,
        query: str,
        query_embedding: list[float] | None = None,
        top_k: int = 5,
    ) -> list[SailingMemoryRecord]: ...


class InMemoryRepository(SailingRepository):
    """Fast, deterministic in-memory repository matching Cloud Firestore semantics."""

    def __init__(self) -> None:
        self._profiles: dict[str, UserProfile] = {}
        self._locations: dict[str, dict[str, SailingLocation]] = {}
        self._caches: dict[str, dict[str, CacheEntry]] = {}
        self._stations: list[TidalStationInfo] = []
        self._stations_expires_at: datetime | None = None
        self._memories: dict[str, list[SailingMemoryRecord]] = {}

    async def get_profile(self, uid: str) -> UserProfile | None:
        return self._profiles.get(uid)

    async def save_profile(self, profile: UserProfile) -> UserProfile:
        updated = profile.model_copy(update={"updated_at": datetime.now(UTC)})
        self._profiles[profile.uid] = updated
        return updated

    async def list_locations(self, uid: str) -> list[SailingLocation]:
        return list(self._locations.get(uid, {}).values())

    async def get_location(self, uid: str, location_id: str) -> SailingLocation | None:
        return self._locations.get(uid, {}).get(location_id)

    async def save_location(self, uid: str, location: SailingLocation) -> SailingLocation:
        self._locations.setdefault(uid, {})[location.id] = location
        return location

    async def delete_location(self, uid: str, location_id: str) -> bool:
        bucket = self._locations.get(uid, {})
        if location_id in bucket:
            del bucket[location_id]
            return True
        return False

    async def get_cache(self, collection: str, key: str) -> CacheEntry | None:
        return self._caches.get(collection, {}).get(key)

    async def set_cache(self, collection: str, entry: CacheEntry) -> None:
        self._caches.setdefault(collection, {})[entry.key] = entry

    async def get_tidal_stations_catalog(self) -> list[TidalStationInfo]:
        if (
            self._stations
            and self._stations_expires_at is not None
            and datetime.now(UTC) < self._stations_expires_at
        ):
            return list(self._stations)
        return []

    async def save_tidal_stations_catalog(self, stations: list[TidalStationInfo]) -> None:
        self._stations = list(stations)
        self._stations_expires_at = datetime.now(UTC) + timedelta(days=30)

    async def save_memory(self, record: SailingMemoryRecord) -> SailingMemoryRecord:
        self._memories.setdefault(record.uid, []).append(record)
        return record

    async def search_memories(
        self,
        uid: str,
        query: str,
        query_embedding: list[float] | None = None,
        top_k: int = 5,
    ) -> list[SailingMemoryRecord]:
        records = self._memories.get(uid, [])
        if not records:
            return []
        terms = {w for w in query.lower().split() if len(w) >= 3}

        def _score(rec: SailingMemoryRecord) -> float:
            vec_score = _cosine_similarity(query_embedding or [], rec.embedding)
            lexical_hits = sum(1 for t in terms if t in rec.summary.lower())
            lexical_score = lexical_hits / max(1, len(terms))
            return (vec_score * 0.7) + (lexical_score * 0.3)

        ranked = sorted(records, key=_score, reverse=True)
        return ranked[:top_k]


class CloudFirestoreRepository(SailingRepository):
    """Production Google Cloud Firestore Native Mode repository."""

    def __init__(self, settings: Settings | None = None) -> None:
        from google.cloud import firestore

        cfg = settings or get_settings()
        self._db = firestore.AsyncClient(
            project=cfg.gcp_project_id or None,
            database=cfg.firestore_database,
        )

    async def get_profile(self, uid: str) -> UserProfile | None:
        snap = await self._db.collection("users").document(uid).get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        data.setdefault("uid", uid)
        return UserProfile.model_validate(data)

    async def save_profile(self, profile: UserProfile) -> UserProfile:
        updated = profile.model_copy(update={"updated_at": datetime.now(UTC)})
        await self._db.collection("users").document(profile.uid).set(
            updated.model_dump(mode="json")
        )
        return updated

    async def list_locations(self, uid: str) -> list[SailingLocation]:
        ref = self._db.collection("users").document(uid).collection("locations")
        docs = [doc async for doc in ref.stream()]
        return [SailingLocation.model_validate(d.to_dict()) for d in docs if d.to_dict()]

    async def get_location(self, uid: str, location_id: str) -> SailingLocation | None:
        snap = (
            await self._db.collection("users")
            .document(uid)
            .collection("locations")
            .document(location_id)
            .get()
        )
        if not snap.exists or not snap.to_dict():
            return None
        return SailingLocation.model_validate(snap.to_dict())

    async def save_location(self, uid: str, location: SailingLocation) -> SailingLocation:
        await (
            self._db.collection("users")
            .document(uid)
            .collection("locations")
            .document(location.id)
            .set(location.model_dump(mode="json"))
        )
        return location

    async def delete_location(self, uid: str, location_id: str) -> bool:
        ref = (
            self._db.collection("users")
            .document(uid)
            .collection("locations")
            .document(location_id)
        )
        snap = await ref.get()
        if not snap.exists:
            return False
        await ref.delete()
        return True

    async def get_cache(self, collection: str, key: str) -> CacheEntry | None:
        snap = await self._db.collection(collection).document(key).get()
        if not snap.exists or not snap.to_dict():
            return None
        return CacheEntry.model_validate(snap.to_dict())

    async def set_cache(self, collection: str, entry: CacheEntry) -> None:
        data = entry.model_dump(mode="json")
        # Persist native Firestore Timestamp on expires_at so Cloud Firestore TTL policy applies
        data["expires_at"] = entry.expires_at
        data["fetched_at"] = entry.fetched_at
        await self._db.collection(collection).document(entry.key).set(data)

    async def get_tidal_stations_catalog(self) -> list[TidalStationInfo]:
        snap = await self._db.collection("tidal_stations").document("uk_catalog_v1").get()
        if not snap.exists or not snap.to_dict():
            return []
        data = snap.to_dict() or {}
        expires_at = data.get("expires_at")
        if isinstance(expires_at, datetime):
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if datetime.now(UTC) >= expires_at:
                return []
        return [TidalStationInfo.model_validate(s) for s in data.get("stations", [])]

    async def save_tidal_stations_catalog(self, stations: list[TidalStationInfo]) -> None:
        now = datetime.now(UTC)
        await self._db.collection("tidal_stations").document("uk_catalog_v1").set(
            {
                "fetched_at": now,
                "expires_at": now + timedelta(days=30),
                "stations": [s.model_dump(mode="json") for s in stations],
            }
        )

    async def save_memory(self, record: SailingMemoryRecord) -> SailingMemoryRecord:
        doc = record.model_dump(mode="json")
        doc["created_at"] = record.created_at
        if record.embedding:
            try:
                from google.cloud.firestore_v1.vector import Vector

                doc["embedding_vec"] = Vector(record.embedding)
            except Exception:
                pass
        await (
            self._db.collection("users")
            .document(record.uid)
            .collection("memories")
            .document(record.memory_id)
            .set(doc)
        )
        return record

    async def search_memories(
        self,
        uid: str,
        query: str,
        query_embedding: list[float] | None = None,
        top_k: int = 5,
    ) -> list[SailingMemoryRecord]:
        col = self._db.collection("users").document(uid).collection("memories")
        if query_embedding:
            try:
                from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
                from google.cloud.firestore_v1.vector import Vector

                vq = col.find_nearest(
                    vector_field="embedding_vec",
                    query_vector=Vector(query_embedding),
                    distance_measure=DistanceMeasure.COSINE,
                    limit=top_k,
                )
                return [
                    SailingMemoryRecord.model_validate(d.to_dict())
                    async for d in vq.stream()
                    if d.to_dict()
                ]
            except Exception:
                # Fallback to in-process ranking if vector index is not provisioned yet
                pass

        docs = [
            SailingMemoryRecord.model_validate(d.to_dict())
            async for d in col.limit(50).stream()
            if d.to_dict()
        ]
        terms = {w for w in query.lower().split() if len(w) >= 3}
        ranked = sorted(
            docs,
            key=lambda r: (
                _cosine_similarity(query_embedding or [], r.embedding) * 0.7
                + (sum(1 for t in terms if t in r.summary.lower()) / max(1, len(terms))) * 0.3
            ),
            reverse=True,
        )
        return ranked[:top_k]


def serialize_weather(points: list[HourlyWeatherPoint]) -> dict[str, Any]:
    """Serialize hourly weather points into a Firestore-safe dict."""
    return {"hourly": [p.model_dump(mode="json") for p in points]}


def deserialize_weather(payload: dict[str, Any]) -> list[HourlyWeatherPoint]:
    """Deserialize cached weather payload back into typed HourlyWeatherPoint list."""
    return [HourlyWeatherPoint.model_validate(item) for item in payload.get("hourly", [])]


def serialize_marine(is_available: bool, points: list[HourlyMarinePoint]) -> dict[str, Any]:
    """Serialize hourly marine points into a Firestore-safe dict."""
    return {
        "is_marine_available": is_available,
        "hourly": [p.model_dump(mode="json") for p in points],
    }


def deserialize_marine(payload: dict[str, Any]) -> tuple[bool, list[HourlyMarinePoint]]:
    """Deserialize cached marine payload."""
    available = bool(payload.get("is_marine_available", False))
    points = [HourlyMarinePoint.model_validate(item) for item in payload.get("hourly", [])]
    return available, points


def serialize_tides(events: list[TidalEvent]) -> dict[str, Any]:
    """Serialize ADMIRALTY tidal events into a Firestore-safe dict."""
    return {"events": [e.model_dump(mode="json") for e in events]}


def deserialize_tides(payload: dict[str, Any]) -> list[TidalEvent]:
    """Deserialize cached tidal events."""
    return [TidalEvent.model_validate(item) for item in payload.get("events", [])]


def new_id() -> str:
    """Return a compact URL-safe unique identifier."""
    return uuid.uuid4().hex[:12]


_REPO_SINGLETON: SailingRepository | None = None


def get_repository(settings: Settings | None = None) -> SailingRepository:
    """Return singleton repository (Cloud Firestore when USE_FIRESTORE=true, else InMemory)."""
    global _REPO_SINGLETON
    if _REPO_SINGLETON is None:
        cfg = settings or get_settings()
        if cfg.use_firestore:
            _REPO_SINGLETON = CloudFirestoreRepository(cfg)
        else:
            _REPO_SINGLETON = InMemoryRepository()
    return _REPO_SINGLETON


def reset_repository(repo: SailingRepository | None = None) -> None:
    """Swap or reset the repository singleton (primarily for isolated tests)."""
    global _REPO_SINGLETON
    _REPO_SINGLETON = repo
