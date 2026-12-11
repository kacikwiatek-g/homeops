"""Persistent ADK session service factory (SQLite DatabaseSessionService + Firestore seam)."""

from __future__ import annotations

import logging
from typing import Any

from google.adk.sessions import BaseSessionService, DatabaseSessionService, InMemorySessionService
from google.adk.sessions.session import Session

from homeops.config import HomeOpsSettings, get_settings

logger = logging.getLogger("homeops.sessions")


class FirestoreSessionAdapter(BaseSessionService):
    """Production Google Cloud Firestore session adapter seam (SESSION_BACKEND=firestore).

    Persists serialized ADK session metadata/state in Cloud Firestore when deployed on GCP.
    """

    def __init__(self, project_id: str, collection: str = "homeops_sessions") -> None:
        self._project_id = project_id
        self._collection = collection
        self._client = None

    def _get_client(self):  # pragma: no cover - requires live GCP credentials
        if self._client is None:
            from google.cloud import firestore  # type: ignore[import-untyped]

            self._client = firestore.AsyncClient(project=self._project_id)
        return self._client

    def _doc_ref(self, app_name: str, user_id: str, session_id: str):  # pragma: no cover
        return (
            self._get_client()
            .collection(self._collection)
            .document(f"{app_name}__{user_id}__{session_id}")
        )

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Session:  # pragma: no cover - requires live GCP credentials
        import uuid

        sid = session_id or f"fs-{uuid.uuid4().hex[:12]}"
        session = Session(id=sid, app_name=app_name, user_id=user_id, state=state or {})
        await self._doc_ref(app_name, user_id, sid).set(session.model_dump(mode="json"))
        return session

    async def get_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        config: Any = None,
    ) -> Session | None:  # pragma: no cover - requires live GCP credentials
        del config
        snap = await self._doc_ref(app_name, user_id, session_id).get()
        if not snap.exists:
            return None
        return Session.model_validate(snap.to_dict())

    async def list_sessions(
        self,
        *,
        app_name: str,
        user_id: str | None = None,
    ) -> Any:  # pragma: no cover - requires live GCP credentials
        from google.adk.sessions.base_session_service import ListSessionsResponse

        query = self._get_client().collection(self._collection).where("app_name", "==", app_name)
        if user_id:
            query = query.where("user_id", "==", user_id)
        sessions = [Session.model_validate(doc.to_dict()) async for doc in query.stream()]
        return ListSessionsResponse(sessions=sessions)

    async def delete_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:  # pragma: no cover - requires live GCP credentials
        await self._doc_ref(app_name, user_id, session_id).delete()


def build_session_service(settings: HomeOpsSettings | None = None) -> BaseSessionService:
    """Create the configured ADK session service (SQLite DatabaseSessionService by default)."""
    cfg = settings or get_settings()
    if cfg.session_backend == "firestore":
        logger.info(
            "session_backend_selected",
            extra={
                "event": "session_service_init",
                "metadata": {
                    "backend": "firestore",
                    "collection": cfg.firestore_collection,
                },
            },
        )
        return FirestoreSessionAdapter(
            project_id=cfg.google_cloud_project,
            collection=cfg.firestore_collection,
        )

    session_db = cfg.resolve_path(cfg.session_db_path)
    session_db.parent.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite+aiosqlite:///{session_db}"
    try:
        service = DatabaseSessionService(db_url=db_url)
        logger.info(
            "session_backend_selected",
            extra={
                "event": "session_service_init",
                "metadata": {"backend": "sqlite", "db_path": str(session_db)},
            },
        )
        return service
    except ImportError:
        logger.warning(
            "database_session_service_fallback",
            extra={
                "event": "session_service_fallback",
                "metadata": {"reason": "sqlalchemy_or_aiosqlite_missing"},
            },
        )
        return InMemorySessionService()
