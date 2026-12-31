"""Persistent Google ADK SessionService backed by Cloud Firestore (with in-memory twin).

Persists multi-turn ADK sessions, scoped state dictionaries, and chronological events
across stateless Cloud Run container restarts under:
- ``agent_sessions/{sessionId}``
- ``agent_sessions/{sessionId}/events/{eventId}``
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from google.adk.events import Event
from google.adk.sessions.base_session_service import (
    BaseSessionService,
    GetSessionConfig,
    ListSessionsResponse,
)
from google.adk.sessions.session import Session

from app.config import Settings, get_settings
from app.observability.pii_redactor import get_pii_redactor


class FirestoreSessionService(BaseSessionService):
    """Cloud Firestore implementation of Google ADK ``BaseSessionService``."""

    def __init__(self, settings: Settings | None = None, use_firestore: bool | None = None) -> None:
        self._settings = settings or get_settings()
        self._use_firestore = (
            self._settings.use_firestore if use_firestore is None else use_firestore
        )
        self._redactor = get_pii_redactor(self._settings)
        self._db: Any = None
        # In-memory mirror used when USE_FIRESTORE=false (local dev / offline tests)
        self._local_sessions: dict[str, Session] = {}

    def _get_db(self) -> Any:
        if self._db is None:
            from google.cloud import firestore

            self._db = firestore.AsyncClient(
                project=self._settings.gcp_project_id or None,
                database=self._settings.firestore_database,
            )
        return self._db

    @staticmethod
    def _doc_key(app_name: str, user_id: str, session_id: str) -> str:
        return f"{app_name}__{user_id}__{session_id}"

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Session:
        """Create and persist a new ADK session in Cloud Firestore."""
        sid = session_id or f"sess_{uuid.uuid4().hex[:12]}"
        now = time.time()
        session = Session(
            id=sid,
            app_name=app_name,
            user_id=user_id,
            state=dict(state or {}),
            events=[],
            last_update_time=now,
        )
        if not self._use_firestore:
            self._local_sessions[self._doc_key(app_name, user_id, sid)] = session
            return session

        db = self._get_db()
        doc_ref = db.collection("agent_sessions").document(self._doc_key(app_name, user_id, sid))
        await doc_ref.set(
            {
                "id": sid,
                "app_name": app_name,
                "user_id": user_id,
                "state": session.state,
                "last_update_time": now,
            }
        )
        return session

    async def get_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        config: GetSessionConfig | None = None,
    ) -> Session | None:
        """Load an existing ADK session and its ordered events from Cloud Firestore."""
        key = self._doc_key(app_name, user_id, session_id)
        if not self._use_firestore:
            session = self._local_sessions.get(key)
            if session is None:
                return None
            events = list(session.events)
            if config is not None:
                if config.after_timestamp is not None:
                    events = [e for e in events if e.timestamp >= config.after_timestamp]
                if config.num_recent_events is not None:
                    events = events[-config.num_recent_events :]
            return session.model_copy(update={"events": events})

        db = self._get_db()
        doc_ref = db.collection("agent_sessions").document(key)
        snap = await doc_ref.get()
        if not snap.exists or not snap.to_dict():
            return None
        meta = snap.to_dict() or {}
        events_query = doc_ref.collection("events").order_by("timestamp")
        event_snaps = [doc async for doc in events_query.stream()]
        fs_events: list[Event] = []
        for e_snap in event_snaps:
            raw = e_snap.to_dict()
            if raw and "event_payload" in raw:
                fs_events.append(Event.model_validate(raw["event_payload"]))

        if config is not None:
            if config.after_timestamp is not None:
                fs_events = [e for e in fs_events if e.timestamp >= config.after_timestamp]
            if config.num_recent_events is not None:
                fs_events = fs_events[-config.num_recent_events :]

        return Session(
            id=str(meta.get("id", session_id)),
            app_name=str(meta.get("app_name", app_name)),
            user_id=str(meta.get("user_id", user_id)),
            state=dict(meta.get("state") or {}),
            events=fs_events,
            last_update_time=float(meta.get("last_update_time", time.time())),
        )

    async def list_sessions(
        self,
        *,
        app_name: str,
        user_id: str | None = None,
    ) -> ListSessionsResponse:
        """List persisted ADK sessions for an application and optional user."""
        if not self._use_firestore:
            matching = [
                s
                for s in self._local_sessions.values()
                if s.app_name == app_name and (user_id is None or s.user_id == user_id)
            ]
            return ListSessionsResponse(sessions=matching)

        db = self._get_db()
        query = db.collection("agent_sessions").where("app_name", "==", app_name)
        if user_id is not None:
            query = query.where("user_id", "==", user_id)
        sessions: list[Session] = []
        async for snap in query.stream():
            meta = snap.to_dict() or {}
            sessions.append(
                Session(
                    id=str(meta.get("id", snap.id)),
                    app_name=app_name,
                    user_id=str(meta.get("user_id", "")),
                    state=dict(meta.get("state") or {}),
                    events=[],
                    last_update_time=float(meta.get("last_update_time", 0.0)),
                )
            )
        return ListSessionsResponse(sessions=sessions)

    async def delete_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        """Delete an ADK session and its event subcollection."""
        key = self._doc_key(app_name, user_id, session_id)
        if not self._use_firestore:
            self._local_sessions.pop(key, None)
            return

        db = self._get_db()
        doc_ref = db.collection("agent_sessions").document(key)
        async for ev in doc_ref.collection("events").stream():
            await ev.reference.delete()
        await doc_ref.delete()

    async def append_event(self, session: Session, event: Event) -> Event:
        """Append an ADK event to the session and persist updated state."""
        await super().append_event(session, event)
        session.last_update_time = event.timestamp or time.time()
        key = self._doc_key(session.app_name, session.user_id, session.id)

        if not self._use_firestore:
            self._local_sessions[key] = session
            return event

        db = self._get_db()
        doc_ref = db.collection("agent_sessions").document(key)
        payload = self._redactor.redact_value(event.model_dump(mode="json"))
        event_id = event.id or f"ev_{uuid.uuid4().hex[:12]}"
        await doc_ref.collection("events").document(event_id).set(
            {
                "timestamp": event.timestamp or time.time(),
                "author": event.author,
                "event_payload": payload,
            }
        )
        await doc_ref.set(
            {
                "id": session.id,
                "app_name": session.app_name,
                "user_id": session.user_id,
                "state": session.state,
                "last_update_time": session.last_update_time,
            },
            merge=True,
        )
        return event
