"""Firebase Authentication ID token verification middleware for FastAPI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status

from app.config import Settings, get_settings

_FIREBASE_INITIALIZED = False


@dataclass(frozen=True)
class AuthenticatedUser:
    """Verified caller identity extracted from a Firebase ID token."""

    uid: str
    display_name: str = "Sailor"
    is_dev_mock: bool = False


def _ensure_firebase_app(settings: Settings) -> bool:
    global _FIREBASE_INITIALIZED
    if _FIREBASE_INITIALIZED:
        return True
    try:
        import firebase_admin

        if not firebase_admin._apps:
            options = {"projectId": settings.firebase_project_id} if settings.firebase_project_id else None
            firebase_admin.initialize_app(options=options)
        _FIREBASE_INITIALIZED = True
        return True
    except Exception:
        return False


def _unauthorized(message: str = "Valid Firebase ID token required.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"error": {"code": "UNAUTHORIZED", "message": message}},
    )


async def get_current_user(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthenticatedUser:
    """FastAPI dependency verifying the ``Authorization: Bearer <token>`` Firebase JWT."""
    if not authorization or not authorization.startswith("Bearer "):
        raise _unauthorized("Missing Authorization Bearer token.")

    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise _unauthorized("Empty Bearer token.")

    # Controlled local dev / CI mock token format: "Bearer dev:<uid>[:<display_name>]"
    if settings.allow_dev_mock_auth and token.startswith("dev:"):
        parts = token.split(":", 2)
        uid = parts[1].strip() if len(parts) > 1 else ""
        if not uid:
            raise _unauthorized("Malformed dev auth token.")
        display_name = parts[2].strip() if len(parts) > 2 and parts[2].strip() else "UK Sailor"
        return AuthenticatedUser(uid=uid, display_name=display_name, is_dev_mock=True)

    if not _ensure_firebase_app(settings):
        raise _unauthorized("Firebase Authentication verifier is not configured.")

    try:
        from firebase_admin import auth as firebase_auth

        decoded = firebase_auth.verify_id_token(token)
        uid = str(decoded.get("uid") or decoded.get("sub") or "").strip()
        if not uid:
            raise _unauthorized("Firebase token missing uid claim.")
        display_name = str(decoded.get("name") or "Sailor")
        return AuthenticatedUser(uid=uid, display_name=display_name, is_dev_mock=False)
    except HTTPException:
        raise
    except Exception as exc:
        raise _unauthorized(f"Invalid or expired Firebase token: {type(exc).__name__}") from exc
