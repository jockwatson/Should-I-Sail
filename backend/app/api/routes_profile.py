"""User profile, unit presets, and ideal sailing conditions API routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth import AuthenticatedUser, get_current_user
from app.domain.schemas import UserProfile, UserProfileUpdate
from app.storage.firestore_repo import get_repository

router = APIRouter(prefix="/api/v1/profile", tags=["profile"])


@router.get("", response_model=UserProfile)
async def get_profile(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> UserProfile:
    """Return the authenticated sailor's saved profile (auto-initializing defaults on first login)."""
    repo = get_repository()
    profile = await repo.get_profile(user.uid)
    if profile is None:
        profile = await repo.save_profile(
            UserProfile(uid=user.uid, display_name=user.display_name)
        )
    return profile


@router.put("", response_model=UserProfile)
async def update_profile(
    body: UserProfileUpdate,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> UserProfile:
    """Update ideal sailing conditions, default session duration, and unit preferences."""
    repo = get_repository()
    existing = await repo.get_profile(user.uid) or UserProfile(
        uid=user.uid, display_name=user.display_name
    )
    updates = body.model_dump(exclude_none=True)
    updated = existing.model_copy(update=updates)
    return await repo.save_profile(updated)
