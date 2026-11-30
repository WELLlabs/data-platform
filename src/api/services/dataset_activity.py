"""Read a dataset's activity log from the fastapi-audit ``audit_logs`` table.

Rows come from ``PortalAuditMiddleware``. A dataset action may be recorded as
events in ``extra_metadata["events"]`` (see ``core.audit_events``) and as
``audit_logs.dataset_id``. Older rows only have the id inside
``query_params``, for example ``{"dataset_id": "<uuid>"}``. This query
matches either place. The audit table may live in a separate database
(``AUDIT_CONTROL_DB_URL``), so user names are looked up in the portal
database afterwards rather than joined in SQL.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from middleware.audit import audit_db_url
from models.user import User
from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

ACTION_LABELS: dict[str, str] = {
    "dataset.viewed": "Viewed dataset",
    "dataset.created": "Created dataset",
    "dataset.updated": "Edited dataset details",
    "dataset.approved": "Approved dataset",
    "dataset.rejected": "Rejected dataset",
    "dataset.deleted": "Deleted dataset",
    "dataset.downloaded": "Downloaded dataset",
    "file.added": "Added file",
    "file.updated": "Edited file details",
    "file.deleted": "Deleted file",
    "file.downloaded": "Downloaded file",
    "owner.added": "Added owner",
    "owner.removed": "Removed owner",
}

# Filter tabs on the dataset page.
ACTION_KINDS: dict[str, tuple[str, ...]] = {
    "edits": (
        "dataset.created",
        "dataset.updated",
        "dataset.approved",
        "dataset.rejected",
        "dataset.deleted",
        "file.added",
        "file.updated",
        "file.deleted",
    ),
    "owners": ("owner.added", "owner.removed"),
    "downloads": ("dataset.downloaded", "file.downloaded"),
}

# Requests that carry a dataset id in the query string but no recorded event.
# GET requests are page reads. They are not listed; only a recorded event on a
# GET (a download) is kept.
_PATH_ACTION = """
CASE a.method || ' ' || a.path
    WHEN 'DELETE /delete_dataset' THEN 'dataset.deleted'
    WHEN 'DELETE /dataset_owners' THEN 'owner.removed'
    ELSE NULL
END
"""
_EFFECTIVE_ACTION = f"COALESCE(ev.value ->> 'action', a.action, {_PATH_ACTION})"
_EVENTS_FROM = f"""
    FROM audit_logs AS a
    LEFT JOIN LATERAL jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(a.extra_metadata::jsonb -> 'events') = 'array'
            THEN a.extra_metadata::jsonb -> 'events'
            ELSE '[]'::jsonb
        END
    ) WITH ORDINALITY AS ev(value, ord) ON TRUE
    WHERE a.status_code < 400
      AND a.path IS DISTINCT FROM '/dataset_activity'
      AND NOT (
            upper(coalesce(a.method, '')) = 'GET'
            AND ev.value IS NULL
          )
      AND COALESCE(
            a.dataset_id::text,
            a.query_params::jsonb ->> 'dataset_id'
          ) = :dataset_id
"""
_KIND_FILTER = f" AND {_EFFECTIVE_ACTION} IN :actions"
_LIST_SELECT = (
    "SELECT a.id, COALESCE(ev.ord, 0) AS ord, a.actor_id, a.actor_email, "
    "a.created_at, a.method, a.path, ev.value AS event, "
    f"{_EFFECTIVE_ACTION} AS action"
)
_LIST_ORDER = " ORDER BY a.created_at DESC, a.id, ev.ord LIMIT :limit OFFSET :offset"


def _statements(kind: str | None):
    where = _EVENTS_FROM + (_KIND_FILTER if kind in ACTION_KINDS else "")
    list_sql = text(_LIST_SELECT + where + _LIST_ORDER)
    count_sql = text("SELECT COUNT(*)" + where)
    if kind in ACTION_KINDS:
        list_sql = list_sql.bindparams(bindparam("actions", expanding=True))
        count_sql = count_sql.bindparams(bindparam("actions", expanding=True))
    return list_sql, count_sql


_engine: AsyncEngine | None = None


def _audit_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(
            audit_db_url(), pool_pre_ping=True, pool_size=2, max_overflow=3
        )
    return _engine


def _as_uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


async def get_dataset_activity(
    session: AsyncSession,
    dataset_id: UUID,
    limit: int,
    offset: int,
    kind: str | None = None,
) -> dict[str, Any]:
    """Return one page of activity for a dataset, newest first.

    ``kind`` narrows the page to one of ``ACTION_KINDS``; anything else means all.
    """
    list_sql, count_sql = _statements(kind)
    ds: dict[str, Any] = {"dataset_id": str(dataset_id)}
    if kind in ACTION_KINDS:
        ds["actions"] = list(ACTION_KINDS[kind])
    async with _audit_engine().connect() as conn:
        total = (await conn.execute(count_sql, ds)).scalar_one()
        rows = (
            await conn.execute(list_sql, {**ds, "limit": limit, "offset": offset})
        ).mappings().all()

    actor_ids = {u for u in (_as_uuid(r["actor_id"]) for r in rows) if u}
    names: dict[str, str] = {}
    if actor_ids:
        result = await session.execute(
            select(User.id, User.full_name).where(User.id.in_(actor_ids))
        )
        names = {str(r.id): r.full_name for r in result}

    items = []
    for r in rows:
        event = r["event"] or {}
        actor_id = str(r["actor_id"])
        if actor_id == "anonymous":
            user_name = "Anonymous"
            user_id = None
        else:
            user_name = names.get(actor_id) or "Deleted user"
            user_id = actor_id if actor_id in names else None
        action = str(event.get("action") or r["action"] or "")
        if not action:
            action = " ".join(part for part in (r.get("method"), r.get("path")) if part)
        if event:
            target_type = event.get("target_type")
            target_id = event.get("target_id")
            target_name = event.get("target_name")
        elif action.startswith("owner."):
            target_type, target_id, target_name = "owner", None, "Owner"
        elif action.startswith("file."):
            target_type, target_id, target_name = "file", None, "File"
        else:
            target_type, target_id, target_name = "dataset", str(dataset_id), "Dataset"
        items.append(
            {
                "id": f"{r['id']}:{r['ord']}",
                "user_id": user_id,
                "user_name": user_name,
                "timestamp": r["created_at"].isoformat() if r["created_at"] else None,
                "action": action,
                "action_label": ACTION_LABELS.get(action, action),
                "target_type": target_type,
                "target_id": target_id,
                "target_name": target_name,
                "changed": event.get("changed") or [],
            }
        )

    return {
        "dataset_id": str(dataset_id),
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "kind": kind if kind in ACTION_KINDS else "all",
        "items": items,
    }

"""Read a dataset's activity log from the fastapi-audit ``audit_logs`` table.

Rows come from ``PortalAuditMiddleware``. A dataset action may be recorded as
events in ``extra_metadata["events"]`` (see ``core.audit_events``) and as
``audit_logs.dataset_id``. Older rows only have the id inside
``query_params``, for example ``{"dataset_id": "<uuid>"}``. This query
matches either place. The audit table may live in a separate database
(``AUDIT_CONTROL_DB_URL``), so user names are looked up in the portal
database afterwards rather than joined in SQL.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from middleware.audit import audit_db_url
from models.user import User
from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

ACTION_LABELS: dict[str, str] = {
    "dataset.viewed": "Viewed dataset",
    "dataset.created": "Created dataset",
    "dataset.updated": "Edited dataset details",
    "dataset.approved": "Approved dataset",
    "dataset.rejected": "Rejected dataset",
    "dataset.deleted": "Deleted dataset",
    "dataset.downloaded": "Downloaded dataset",
    "file.added": "Added file",
    "file.updated": "Edited file details",
    "file.deleted": "Deleted file",
    "file.downloaded": "Downloaded file",
    "owner.added": "Added owner",
    "owner.removed": "Removed owner",
}

# Filter tabs on the dataset page.
ACTION_KINDS: dict[str, tuple[str, ...]] = {
    "edits": (
        "dataset.created",
        "dataset.updated",
        "dataset.approved",
        "dataset.rejected",
        "dataset.deleted",
        "file.added",
        "file.updated",
        "file.deleted",
    ),
    "owners": ("owner.added", "owner.removed"),
    "downloads": ("dataset.downloaded", "file.downloaded"),
}

# Requests that carry a dataset id in the query string but no recorded event.
_PATH_ACTION = """
CASE a.method || ' ' || a.path
    WHEN 'GET /dataset_info' THEN 'dataset.viewed'
    WHEN 'GET /download_dataset' THEN 'dataset.downloaded'
    WHEN 'DELETE /delete_dataset' THEN 'dataset.deleted'
    WHEN 'DELETE /dataset_owners' THEN 'owner.removed'
    ELSE NULL
END
"""
_EFFECTIVE_ACTION = f"COALESCE(ev.value ->> 'action', a.action, {_PATH_ACTION})"
_EVENTS_FROM = f"""
    FROM audit_logs AS a
    LEFT JOIN LATERAL jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(a.extra_metadata::jsonb -> 'events') = 'array'
            THEN a.extra_metadata::jsonb -> 'events'
            ELSE '[]'::jsonb
        END
    ) WITH ORDINALITY AS ev(value, ord) ON TRUE
    WHERE a.status_code < 400
      AND a.path IS DISTINCT FROM '/dataset_activity'
      AND COALESCE(
            a.dataset_id::text,
            a.query_params::jsonb ->> 'dataset_id'
          ) = :dataset_id
"""
_KIND_FILTER = f" AND {_EFFECTIVE_ACTION} IN :actions"
_LIST_SELECT = (
    "SELECT a.id, COALESCE(ev.ord, 0) AS ord, a.actor_id, a.actor_email, "
    "a.created_at, a.method, a.path, ev.value AS event, "
    f"{_EFFECTIVE_ACTION} AS action"
)
_LIST_ORDER = " ORDER BY a.created_at DESC, a.id, ev.ord LIMIT :limit OFFSET :offset"


def _statements(kind: str | None):
    where = _EVENTS_FROM + (_KIND_FILTER if kind in ACTION_KINDS else "")
    list_sql = text(_LIST_SELECT + where + _LIST_ORDER)
    count_sql = text("SELECT COUNT(*)" + where)
    if kind in ACTION_KINDS:
        list_sql = list_sql.bindparams(bindparam("actions", expanding=True))
        count_sql = count_sql.bindparams(bindparam("actions", expanding=True))
    return list_sql, count_sql


_engine: AsyncEngine | None = None


def _audit_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(
            audit_db_url(), pool_pre_ping=True, pool_size=2, max_overflow=3
        )
    return _engine


def _as_uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


async def get_dataset_activity(
    session: AsyncSession,
    dataset_id: UUID,
    limit: int,
    offset: int,
    kind: str | None = None,
) -> dict[str, Any]:
    """Return one page of activity for a dataset, newest first.

    ``kind`` narrows the page to one of ``ACTION_KINDS``; anything else means all.
    """
    list_sql, count_sql = _statements(kind)
    ds: dict[str, Any] = {"dataset_id": str(dataset_id)}
    if kind in ACTION_KINDS:
        ds["actions"] = list(ACTION_KINDS[kind])
    async with _audit_engine().connect() as conn:
        total = (await conn.execute(count_sql, ds)).scalar_one()
        rows = (
            await conn.execute(list_sql, {**ds, "limit": limit, "offset": offset})
        ).mappings().all()

    actor_ids = {u for u in (_as_uuid(r["actor_id"]) for r in rows) if u}
    names: dict[str, str] = {}
    if actor_ids:
        result = await session.execute(
            select(User.id, User.full_name).where(User.id.in_(actor_ids))
        )
        names = {str(r.id): r.full_name for r in result}

    items = []
    for r in rows:
        event = r["event"] or {}
        actor_id = str(r["actor_id"])
        if actor_id == "anonymous":
            user_name = "Anonymous"
            user_id = None
        else:
            user_name = names.get(actor_id) or "Deleted user"
            user_id = actor_id if actor_id in names else None
        action = str(event.get("action") or r["action"] or "")
        if not action:
            action = " ".join(part for part in (r.get("method"), r.get("path")) if part)
        if event:
            target_type = event.get("target_type")
            target_id = event.get("target_id")
            target_name = event.get("target_name")
        elif action.startswith("owner."):
            target_type, target_id, target_name = "owner", None, "Owner"
        elif action.startswith("file."):
            target_type, target_id, target_name = "file", None, "File"
        else:
            target_type, target_id, target_name = "dataset", str(dataset_id), "Dataset"
        items.append(
            {
                "id": f"{r['id']}:{r['ord']}",
                "user_id": user_id,
                "user_name": user_name,
                "timestamp": r["created_at"].isoformat() if r["created_at"] else None,
                "action": action,
                "action_label": ACTION_LABELS.get(action, action),
                "target_type": target_type,
                "target_id": target_id,
                "target_name": target_name,
                "changed": event.get("changed") or [],
            }
        )

    return {
        "dataset_id": str(dataset_id),
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "kind": kind if kind in ACTION_KINDS else "all",
        "items": items,
    }
