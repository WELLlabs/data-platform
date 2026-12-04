"""Persist user actions with fastapi-audit.

The portal authenticates with a Redis session cookie and an ``X-API-Key``
header. fastapi-audit only reads a JWT ``Authorization`` bearer token, so
this middleware resolves the portal session first and supplies that actor.
Client-supplied bearer tokens are ignored.
"""

from __future__ import annotations

import json
import logging
import os
from contextvars import ContextVar, Token
from typing import Any
from uuid import UUID

from core.audit_events import current_events, reset_events, start_events
from core.config import settings
from fastapi_audit import AuditConfig, AuditMiddleware
from fastapi_audit.writer import AuditWriter
from sqlalchemy import select, text
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import Receive, Scope, Send

logger = logging.getLogger("audit")

_UNSET = object()
_resolved_actor: ContextVar[dict[str, Any] | None | object] = ContextVar(
    "portal_audit_actor",
    default=_UNSET,
)

_ANONYMOUS_ACTOR = {
    "actor_id": "anonymous",
    "actor_type": "anonymous",
    "actor_email": None,
}

# Columns the portal never reads and fastapi-audit leaves empty.
UNUSED_AUDIT_COLUMNS = (
    "tenant_id",
    "tenant_slug",
    "route_pattern",
    "request_snapshot",
    "response_snapshot",
    "orm_diffs",
)

_INSERT_AUDIT_LOG = text(
    """
    INSERT INTO audit_logs (
        id, request_id, actor_id, actor_type, actor_email,
        method, path, query_params, ip_address, user_agent,
        status_code, response_time_ms, action, extra_metadata,
        dataset_id, created_at
    ) VALUES (
        gen_random_uuid(), :request_id, :actor_id, :actor_type, :actor_email,
        :method, :path, CAST(:query_params AS json), :ip_address, :user_agent,
        :status_code, :response_time_ms, :action, CAST(:extra_metadata AS json),
        CAST(:dataset_id AS uuid), now()
    )
    """
)

_redis = None


def audit_db_url() -> str:
    """Async Postgres URL for the audit table."""
    raw = os.environ.get("AUDIT_CONTROL_DB_URL", "").strip() or settings.POSTGRES_URL
    if raw.startswith("postgresql://"):
        return "postgresql+asyncpg://" + raw[len("postgresql://") :]
    if raw.startswith("postgres://"):
        return "postgresql+asyncpg://" + raw[len("postgres://") :]
    return raw


def build_audit_config() -> AuditConfig:
    return AuditConfig(
        control_db_url=audit_db_url(),
        redact_fields={"apikey", "api_key", "cookie", "session", "hashed_password"},
        exclude_paths={"/branding", "/api/branding"},
        capture_request_body=settings.AUDIT_CAPTURE_REQUEST_BODY,
        capture_response_body=settings.AUDIT_CAPTURE_RESPONSE_BODY,
        capture_orm_diffs=False,
        log_anonymous=settings.AUDIT_LOG_ANONYMOUS,
        trusted_proxy_depth=settings.AUDIT_TRUSTED_PROXY_DEPTH,
    )


def actor_from_user(*, user_id: Any, email: str | None, is_superuser: bool) -> dict[str, Any]:
    return {
        "actor_id": str(user_id),
        "actor_type": "platform_admin" if is_superuser else "tenant_user",
        "actor_email": email,
    }


def _json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value)


class PortalAuditWriter(AuditWriter):
    """Write audit rows without the columns this portal does not use.

    fastapi-audit's model still inserts tenant, snapshot, and ORM-diff
    columns. Those are dropped from ``audit_logs``, so inserts go through
    SQL that only names the columns that remain, including ``dataset_id``.
    """

    async def _write_async(self, audit_data: dict[str, Any]) -> None:
        if not self._session_factory:
            return

        dataset_id = audit_data.get("dataset_id")
        params = {
            "request_id": audit_data.get("request_id"),
            "actor_id": audit_data.get("actor_id"),
            "actor_type": audit_data.get("actor_type") or "anonymous",
            "actor_email": audit_data.get("actor_email"),
            "method": audit_data.get("method") or "UNKNOWN",
            "path": audit_data.get("path") or "",
            "query_params": _json_or_none(audit_data.get("query_params")),
            "ip_address": audit_data.get("ip_address") or "unknown",
            "user_agent": audit_data.get("user_agent"),
            "status_code": audit_data.get("status_code") or 0,
            "response_time_ms": audit_data.get("response_time_ms") or 0,
            "action": audit_data.get("action"),
            "extra_metadata": _json_or_none(audit_data.get("extra_metadata")),
            "dataset_id": str(dataset_id) if dataset_id else None,
        }
        async with self._session_factory() as session:
            try:
                await session.execute(_INSERT_AUDIT_LOG, params)
                await session.commit()
            except Exception:
                logger.error("Failed to write audit log", exc_info=True)
                try:
                    await session.rollback()
                except Exception:
                    pass


async def ensure_audit_schema(conn) -> None:
    """Add ``dataset_id`` and drop columns the activity log does not use."""
    await conn.execute(
        text("ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS dataset_id uuid")
    )
    for column in UNUSED_AUDIT_COLUMNS:
        await conn.execute(
            text(f"ALTER TABLE audit_logs DROP COLUMN IF EXISTS {column}")
        )
    await conn.execute(text("DROP INDEX IF EXISTS ix_audit_logs_activity"))
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_audit_logs_dataset_activity "
            "ON audit_logs (dataset_id, created_at DESC) "
            "WHERE dataset_id IS NOT NULL AND action IS NOT NULL"
        )
    )


# Downloads by people who are not signed in are kept even when
# AUDIT_LOG_ANONYMOUS is off: the download form details go into the dataset log.
_PUBLIC_DOWNLOAD_PATHS = frozenset({"/download_url", "/download_dataset"})


def is_public_download_path(path: str) -> bool:
    if path.startswith("/api/"):
        path = path[len("/api") :]
    return path in _PUBLIC_DOWNLOAD_PATHS


def is_auth_audit_path(path: str) -> bool:
    """Login and registration have no session cookie yet, but must be stored."""
    return path == "/auth" or path.startswith("/auth/")


def _redis_client():
    global _redis
    if _redis is None:
        from redis.asyncio import Redis

        _redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    return _redis


async def _user_row(**filters: Any):
    from db.session import SessionLocal
    from models.user import User

    async with SessionLocal() as session:
        result = await session.execute(
            select(User.id, User.email, User.is_superuser).filter_by(**filters).limit(1)
        )
        return result.first()


async def resolve_request_actor(scope: Scope) -> dict[str, Any] | None:
    """Map the portal session cookie or API key to an audit actor."""
    request = Request(scope)
    session_token = request.cookies.get(settings.COOKIE_NAME)
    if session_token:
        try:
            user_id = await _redis_client().get(session_token)
        except Exception:
            logger.warning("Audit session lookup failed", exc_info=True)
            user_id = None
        if user_id:
            try:
                row = await _user_row(id=UUID(str(user_id)))
            except Exception:
                logger.warning("Audit user lookup failed", exc_info=True)
                row = None
            if row is not None:
                return actor_from_user(
                    user_id=row.id,
                    email=row.email,
                    is_superuser=bool(row.is_superuser),
                )

    api_key = (request.headers.get("x-api-key") or "").strip()
    if not api_key:
        return None
    try:
        row = await _user_row(apikey=api_key)
    except Exception:
        logger.warning("Audit API key lookup failed", exc_info=True)
        return None
    if row is None:
        return None
    return actor_from_user(
        user_id=row.id,
        email=row.email,
        is_superuser=bool(row.is_superuser),
    )


class PortalAuditMiddleware(AuditMiddleware):
    """Audit middleware that attributes rows to portal users."""

    async def initialize(self) -> None:
        if self._initialized:
            return
        self._writer = PortalAuditWriter(self._config)
        await self._writer.initialize()
        self._initialized = True

    async def _handle_http_request(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        try:
            actor = await resolve_request_actor(scope)
        except Exception:
            logger.warning("Audit actor resolution failed", exc_info=True)
            actor = None

        path = scope.get("path", "")
        if actor is None and (
            is_auth_audit_path(path) or is_public_download_path(path)
        ):
            actor = _ANONYMOUS_ACTOR

        token: Token[Any] = _resolved_actor.set(actor)
        events_token = start_events()
        try:
            await super()._handle_http_request(scope, receive, send)
        finally:
            reset_events(events_token)
            _resolved_actor.reset(token)

    def _build_audit_data(self, **kwargs: Any) -> dict[str, Any]:
        """Add the dataset activity events recorded during the request."""
        data = super()._build_audit_data(**kwargs)
        events = current_events()
        dataset_id = None
        if events:
            data["action"] = events[0]["action"]
            data["extra_metadata"] = {"events": events}
            dataset_id = next(
                (
                    event.get("dataset_id")
                    for event in events
                    if event.get("dataset_id")
                ),
                None,
            )
        if not dataset_id:
            params = data.get("query_params") or {}
            if isinstance(params, dict):
                raw = params.get("dataset_id")
                dataset_id = str(raw).strip() if raw else None
        if dataset_id:
            data["dataset_id"] = dataset_id
        return data

    def _extract_actor(self, headers: Headers) -> dict[str, Any] | None:
        resolved = _resolved_actor.get()
        if resolved is not _UNSET:
            return resolved if isinstance(resolved, dict) else None
        return super()._extract_actor(headers)
