"""Integration tests for FastAPI REST/SSE API, Firebase Auth isolation, UK V1 bounds, and HITL."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.routes_chat import reset_agent_runtime
from app.config import Settings
from app.main import create_app
from app.storage.firestore_repo import InMemoryRepository, reset_repository


@pytest.mark.asyncio
async def test_auth_401_cross_user_isolation_uk_bounds_and_demo_mode() -> None:
    reset_repository(InMemoryRepository())
    reset_agent_runtime(None)
    app = create_app(Settings(allow_dev_mock_auth=True, use_firestore=False))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Health & Public Demo Mode work without auth
        health = await client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["scope"] == "uk_v1_coastal_and_inland"

        demo = await client.get("/api/v1/demo/assess?unit_system=imperial&duration_hours=4")
        assert demo.status_code == 200
        demo_body = demo.json()
        assert len(demo_body["verdicts"]) == 2
        assert demo_body["verdicts"][0]["is_coastal"] is True
        assert demo_body["verdicts"][1]["is_coastal"] is False

        # 2. Protected routes reject unauthenticated requests with 401 structured error
        unauth = await client.get("/api/v1/profile")
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

        # 3. User A saves Cowes (UK coastal) & attempts Marseille (non-UK -> 422 rejected)
        headers_a = {"Authorization": "Bearer dev:user-a:Alice"}
        headers_b = {"Authorization": "Bearer dev:user-b:Bob"}

        non_uk = await client.post(
            "/api/v1/locations",
            headers=headers_a,
            json={"name": "Marseille", "latitude": 43.296, "longitude": 5.369},
        )
        assert non_uk.status_code == 422
        assert non_uk.json()["error"]["code"] == "LOCATION_OUTSIDE_UK_V1_SCOPE"

        created = await client.post(
            "/api/v1/locations",
            headers=headers_a,
            json={"name": "Cowes", "latitude": 50.763, "longitude": -1.300},
        )
        assert created.status_code == 201
        loc_a = created.json()
        assert loc_a["is_coastal"] is True
        assert loc_a["nearest_station_id"] == "0060"

        # 4. Cross-user isolation: User B cannot see or delete User A's location
        list_b = await client.get("/api/v1/locations", headers=headers_b)
        assert list_b.status_code == 200
        assert list_b.json() == []

        del_b = await client.delete(f"/api/v1/locations/{loc_a['id']}", headers=headers_b)
        assert del_b.status_code == 404

        # 5. Profile update & HITL chat confirmation flow
        hitl = await client.post(
            "/api/v1/chat",
            headers=headers_a,
            json={"message": "Raise my max gust limit to 28 knots and switch to metric"},
        )
        assert hitl.status_code == 200
        hitl_body = hitl.json()
        assert hitl_body["pending_confirmation"] is not None

        confirm = await client.post(
            "/api/v1/chat/confirm",
            headers=headers_a,
            json={
                "session_id": hitl_body["session_id"],
                "confirmation_id": hitl_body["pending_confirmation"]["confirmation_id"],
                "approved": True,
            },
        )
        assert confirm.status_code == 200
        prof_a = await client.get("/api/v1/profile", headers=headers_a)
        assert prof_a.json()["unit_system"] == "metric"
        assert prof_a.json()["ideal_conditions"]["hard_max_gust_kn"] == 28.0
