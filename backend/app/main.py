"""FastAPI entrypoint serving REST/SSE agent APIs and the compiled React SPA in one Cloud Run container."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes_assess import router as assess_router
from app.api.routes_chat import router as chat_router
from app.api.routes_locations import router as locations_router
from app.api.routes_profile import router as profile_router
from app.config import Settings, get_settings
from app.observability.logging import configure_logging, get_logger
from app.observability.tracing import configure_tracing, instrument_runtime

FRONTEND_DIST_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory wiring observability, routers, error shaping, and SPA static mount."""
    cfg = settings or get_settings()
    configure_tracing(cfg)
    configure_logging(cfg)
    logger = get_logger("app.lifecycle")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "should_i_sail_started",
            event_type="app.lifecycle.start",
            app_env=cfg.app_env,
            storage="firestore" if cfg.use_firestore else "in_memory",
            model_fast=cfg.model_fast,
            model_reasoning=cfg.model_reasoning,
        )
        yield
        logger.info("should_i_sail_stopped", event_type="app.lifecycle.stop")

    application = FastAPI(
        title="Should-I-Sail API",
        version=cfg.app_version,
        description="UK coastal & inland agentic sailing advisor powered by Google ADK, Cloud Run, Firebase Auth, and Cloud Firestore.",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(HTTPException)
    async def structured_http_exception_handler(
        _request: Request, exc: HTTPException
    ) -> JSONResponse:
        if isinstance(exc.detail, dict) and "error" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": f"HTTP_{exc.status_code}", "message": str(exc.detail)}},
        )

    @application.get("/api/v1/health", tags=["system"])
    async def health_check() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": cfg.app_version,
            "storage": "firestore" if cfg.use_firestore else "in_memory",
            "scope": "uk_v1_coastal_and_inland",
        }

    application.include_router(profile_router)
    application.include_router(locations_router)
    application.include_router(assess_router)
    application.include_router(chat_router)

    instrument_runtime(application)

    # Mount compiled React SPA if present (single Cloud Run container architecture)
    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    index_file = FRONTEND_DIST_DIR / "index.html"
    if index_file.is_file():

        @application.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = FRONTEND_DIST_DIR / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index_file)

    return application


app = create_app()
