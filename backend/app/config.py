"""Application configuration and Google Cloud Secret Manager loader.

All API keys and sensitive configuration are loaded exclusively from environment
variables or Google Cloud Secret Manager—never hardcoded in source code.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime settings for Should-I-Sail."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "should-i-sail"
    app_version: str = "1.0.0"
    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")
    port: int = Field(default=8080, ge=1, le=65535)

    # Google Cloud & Storage
    gcp_project_id: str = Field(default="")
    gcp_region: str = Field(default="europe-west2")
    use_firestore: bool = Field(default=False)
    firestore_database: str = Field(default="(default)")

    # External APIs
    admiralty_api_base_url: str = Field(
        default="https://admiraltyapi.azure-api.net/uktidalapi"
    )
    admiralty_api_key: str = Field(default="")
    admiralty_secret_name: str = Field(default="admiralty-tidal-api-key")

    open_meteo_forecast_url: str = Field(default="https://api.open-meteo.com/v1/forecast")
    open_meteo_marine_url: str = Field(default="https://marine-api.open-meteo.com/v1/marine")
    open_meteo_geocoding_url: str = Field(
        default="https://geocoding-api.open-meteo.com/v1/search"
    )

    # Upstream HTTP & Cache budgets
    upstream_timeout_seconds: float = Field(default=5.0, gt=0.0)
    upstream_max_retries: int = Field(default=2, ge=0, le=5)
    cache_ttl_hours: int = Field(default=24, ge=1, le=168)
    stale_fallback_max_hours: int = Field(default=48, ge=24, le=168)
    force_refresh_cooldown_minutes: int = Field(default=60, ge=1, le=1440)
    coastal_station_max_distance_km: float = Field(default=30.0, gt=0.0)

    # Google ADK & Gemini Strategic Model Routing
    google_genai_use_vertexai: bool = Field(default=False)
    gemini_api_key: str = Field(default="")
    gemini_secret_name: str = Field(default="gemini-api-key")
    model_fast: str = Field(default="gemini-3.5-flash-lite")
    model_reasoning: str = Field(default="gemini-3.8-flash")
    max_tool_calls_per_turn: int = Field(default=8, ge=1, le=30)
    max_llm_calls_per_turn: int = Field(default=6, ge=1, le=20)

    # Observability & Privacy
    enable_cloud_trace: bool = Field(default=False)
    enable_cloud_dlp: bool = Field(default=False)
    pii_hash_salt: str = Field(default="should-i-sail-local-dev-salt")

    # Firebase Auth
    firebase_project_id: str = Field(default="")
    allow_dev_mock_auth: bool = Field(default=True)

    def resolve_secret(self, env_value: str, secret_name: str) -> str:
        """Resolve a secret from an injected env value or Google Cloud Secret Manager.

        Placeholder values beginning with ``replace-with-`` are ignored so local
        templates never pass invalid credentials upstream.
        """
        cleaned = env_value.strip()
        if cleaned and not cleaned.startswith("replace-with-"):
            return cleaned
        if not self.gcp_project_id or not secret_name:
            return ""
        return _fetch_secret_from_gcp(self.gcp_project_id, secret_name)

    def get_admiralty_api_key(self) -> str:
        """Return the ADMIRALTY subscription key via env injection or Secret Manager."""
        return self.resolve_secret(self.admiralty_api_key, self.admiralty_secret_name)

    def get_gemini_api_key(self) -> str:
        """Return the Gemini API key if not using Vertex AI Application Default Credentials."""
        return self.resolve_secret(self.gemini_api_key, self.gemini_secret_name)


@lru_cache(maxsize=8)
def _fetch_secret_from_gcp(project_id: str, secret_name: str) -> str:
    """Fetch the latest version of a secret from Google Cloud Secret Manager."""
    try:
        from google.cloud import secretmanager

        client = secretmanager.SecretManagerServiceClient()
        resource_name = f"projects/{project_id}/secrets/{secret_name}/versions/latest"
        response = client.access_secret_version(request={"name": resource_name})
        return response.payload.data.decode("utf-8").strip()
    except Exception:
        return ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
