"""Favourite UK sailing locations management and UK venue search routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.auth import AuthenticatedUser, get_current_user
from app.clients.environmental_service import EnvironmentalDataService
from app.clients.open_meteo import OpenMeteoClient
from app.domain.schemas import (
    LocaleSearchResult,
    SailingLocation,
    SailingLocationCreate,
)
from app.domain.units import is_within_uk_bounds, quantize_locale_key
from app.storage.firestore_repo import get_repository, new_id

router = APIRouter(prefix="/api/v1/locations", tags=["locations"])


@router.get("/search", response_model=list[LocaleSearchResult])
async def search_uk_locations(
    q: Annotated[str, Query(max_length=100, description="UK port, bay, harbour, or inland lake name.")] = "",
    limit: Annotated[int, Query(ge=1, le=12)] = 8,
) -> list[LocaleSearchResult]:
    """Search curated UK coastal/inland sailing spots plus Open-Meteo GB Geocoding."""
    client = OpenMeteoClient()
    return await client.search_uk_locales(q, limit=limit)


@router.get("", response_model=list[SailingLocation])
async def list_locations(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> list[SailingLocation]:
    """List the authenticated sailor's saved UK favourite sailing locations."""
    repo = get_repository()
    return await repo.list_locations(user.uid)


@router.post("", response_model=SailingLocation, status_code=status.HTTP_201_CREATED)
async def create_location(
    body: SailingLocationCreate,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> SailingLocation:
    """Save a UK favourite sailing venue, enforcing UK V1 bounds and resolving ADMIRALTY station."""
    if not is_within_uk_bounds(body.latitude, body.longitude):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "error": {
                    "code": "LOCATION_OUTSIDE_UK_V1_SCOPE",
                    "message": "Should-I-Sail V1 supports UK coastal and inland sailing venues only (lat 49.5..61.0, lon -8.6..2.1).",
                }
            },
        )

    repo = get_repository()
    env_service = EnvironmentalDataService(repo=repo)
    station_match = await env_service.resolve_uk_station(body.latitude, body.longitude)

    if body.is_coastal is False:
        is_coastal = False
        station_id, station_name, dist_km = None, None, None
    elif station_match is not None:
        is_coastal = True
        station, dist_km = station_match
        station_id, station_name = station.station_id, station.name
    else:
        is_coastal = False
        station_id, station_name, dist_km = None, None, None

    location = SailingLocation(
        id=f"loc_{new_id()}",
        name=body.name.strip(),
        latitude=round(body.latitude, 4),
        longitude=round(body.longitude, 4),
        locale_key=quantize_locale_key(body.latitude, body.longitude),
        timezone=body.timezone,
        is_coastal=is_coastal,
        nearest_station_id=station_id,
        nearest_station_name=station_name,
        station_distance_km=dist_km,
        custom_conditions=body.custom_conditions,
    )
    return await repo.save_location(user.uid, location)


@router.delete("/{location_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_location(
    location_id: str,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> Response:
    """Delete a saved favourite sailing location owned by the authenticated user."""
    repo = get_repository()
    deleted = await repo.delete_location(user.uid, location_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "LOCATION_NOT_FOUND", "message": "Location not found."}},
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
