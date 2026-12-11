"""Centralized secret accessor with GCP Secret Manager and local env-var fallback."""

from __future__ import annotations

import logging
import os
from typing import Protocol

from homeops.config import HomeOpsSettings, get_settings

logger = logging.getLogger("homeops.secrets")


class SecretBackend(Protocol):
    """Protocol for secret retrieval backends."""

    def get_secret(self, name: str, *, version: str = "latest") -> str | None: ...


class EnvSecretBackend:
    """Local development secret backend reading strictly from environment variables."""

    def get_secret(self, name: str, *, version: str = "latest") -> str | None:
        del version
        value = os.getenv(name)
        return value.strip() if value else None


class GcpSecretManagerBackend:
    """Google Cloud Secret Manager adapter enabled when USE_SECRET_MANAGER=true."""

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google.cloud import secretmanager  # type: ignore[import-untyped]

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def get_secret(self, name: str, *, version: str = "latest") -> str | None:
        resource_name = f"projects/{self._project_id}/secrets/{name}/versions/{version}"
        try:
            client = self._get_client()
            response = client.access_secret_version(request={"name": resource_name})
            return response.payload.data.decode("utf-8").strip()
        except Exception as exc:  # pragma: no cover - requires live GCP credentials
            logger.warning(
                "secret_manager_lookup_failed",
                extra={
                    "event": "secret_lookup_error",
                    "metadata": {"secret_name": name, "error_type": type(exc).__name__},
                },
            )
            return None


class SecretAccessor:
    """Single entry point for reading secrets without logging or hardcoding values."""

    def __init__(
        self,
        settings: HomeOpsSettings | None = None,
        backend: SecretBackend | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._cache: dict[str, str] = {}
        if backend is not None:
            self._backend = backend
        elif self._settings.use_secret_manager:
            self._backend = GcpSecretManagerBackend(self._settings.google_cloud_project)
        else:
            self._backend = EnvSecretBackend()

    def get(
        self,
        name: str,
        *,
        default: str | None = None,
        required: bool = False,
        version: str = "latest",
    ) -> str | None:
        """Fetch a secret by logical name, caching in-memory without ever logging its value."""
        cache_key = f"{name}:{version}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        value = self._backend.get_secret(name, version=version)
        if value is None and self._settings.use_secret_manager:
            # Graceful fallback to environment variable when Secret Manager lookup returns None
            value = EnvSecretBackend().get_secret(name)

        if value:
            self._cache[cache_key] = value
            return value

        if required:
            raise RuntimeError(
                f"Required secret '{name}' is not configured in Secret Manager or environment."
            )
        return default

    def clear_cache(self) -> None:
        """Clear cached secrets from memory."""
        self._cache.clear()
