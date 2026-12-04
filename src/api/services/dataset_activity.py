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

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from middleware.audit import audit_db_url
from models.user import User
from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

ANONYMOUS_ACTOR = "anonymous"
ANONYMOUS_LABEL = "Not signed in"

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
    "file.cloud_native_deleted": "Removed cloud-optimised copy",
    "owner.added": "Added owner",
    "owner.removed": "Removed owner",
}

# Groups offered in the "Type" filter.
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
        "file.cloud_native_deleted",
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
_EVENTS_FROM = """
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
# Text search covers the item name, the signed-in actor's email, and the
# details given on the public download form.
_SEARCH_FILTER = """
      AND (
            ev.value ->> 'target_name' ILIKE :q ESCAPE '\\'
         OR a.actor_email ILIKE :q ESCAPE '\\'
         OR ev.value -> 'requester' ->> 'name' ILIKE :q ESCAPE '\\'
         OR ev.value -> 'requester' ->> 'email' ILIKE :q ESCAPE '\\'
         OR ev.value -> 'requester' ->> 'organisation' ILIKE :q ESCAPE '\\'
         OR ev.value -> 'requester' ->> 'purpose' ILIKE :q ESCAPE '\\'
          )
"""
_LIST_SELECT = (
    "SELECT a.id, COALESCE(ev.ord, 0) AS ord, a.actor_id, a.actor_email, "
    "a.created_at, a.method, a.path, ev.value AS event, "
    f"{_EFFECTIVE_ACTION} AS action"
)
_LIST_ORDER = " ORDER BY a.created_at DESC, a.id, ev.ord LIMIT :limit OFFSET :offset"


@dataclass(frozen=True)
class ActivityFilters:
    """Narrowing applied to one activity query. Empty fields mean "any"."""

    kind: str | None = None
    action: str | None = None
    actor: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    q: str | None = None

    def actions(self) -> list[str] | None:
        if self.action and self.action in ACTION_LABELS:
            return [self.action]
        if self.kind in ACTION_KINDS:
            return list(ACTION_KINDS[self.kind])
        return None


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _where(filters: ActivityFilters, params: dict[str, Any]) -> tuple[str, bool]:
    """SQL after FROM, and whether the ``actions`` list is bound."""
    sql = _EVENTS_FROM
    actions = filters.actions()
    if actions:
        sql += f" AND {_EFFECTIVE_ACTION} IN :actions"
        params["actions"] = actions
    if filters.actor:
        sql += " AND a.actor_id = :actor_id"
        params["actor_id"] = filters.actor
    if filters.since is not None:
        sql += " AND a.created_at >= :since"
        params["since"] = filters.since
    if filters.until is not None:
        sql += " AND a.created_at < :until"
        params["until"] = filters.until
    q = (filters.q or "").strip()
    if q:
        sql += _SEARCH_FILTER
        params["q"] = _like(q[:200])
    return sql, bool(actions)


def _statements(filters: ActivityFilters, params: dict[str, Any]):
    where, has_actions = _where(filters, params)
    list_sql = text(_LIST_SELECT + where + _LIST_ORDER)
    count_sql = text("SELECT COUNT(*)" + where)
    if has_actions:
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


async def _user_names(session: AsyncSession, actor_ids: set[UUID]) -> dict[str, str]:
    if not actor_ids:
        return {}
    result = await session.execute(
        select(User.id, User.full_name).where(User.id.in_(actor_ids))
    )
    return {str(r.id): r.full_name for r in result}


def _requester(event: dict[str, Any]) -> dict[str, str] | None:
    raw = event.get("requester")
    if not isinstance(raw, dict):
        return None
    out = {
        key: str(raw.get(key) or "")
        for key in ("name", "email", "organisation", "purpose")
    }
    return out if any(out.values()) else None


def activity_item(
    row: Any, names: dict[str, str], dataset_id: UUID
) -> dict[str, Any]:
    """One row of the activity response."""
    event = row["event"] or {}
    actor_id = str(row["actor_id"])
    requester = _requester(event)
    if actor_id == ANONYMOUS_ACTOR:
        user_name = (requester or {}).get("name") or ANONYMOUS_LABEL
        user_id = None
    else:
        user_name = names.get(actor_id) or "Deleted user"
        user_id = actor_id if actor_id in names else None
    action = str(event.get("action") or row["action"] or "")
    if not action:
        action = " ".join(
            part for part in (row.get("method"), row.get("path")) if part
        )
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
    return {
        "id": f"{row['id']}:{row['ord']}",
        "user_id": user_id,
        "user_name": user_name,
        "signed_in": actor_id != ANONYMOUS_ACTOR,
        "timestamp": row["created_at"].isoformat() if row["created_at"] else None,
        "action": action,
        "action_label": ACTION_LABELS.get(action, action),
        "target_type": target_type,
        "target_id": target_id,
        "target_name": target_name,
        "changed": event.get("changed") or [],
        "requester": requester,
    }


async def get_dataset_activity(
    session: AsyncSession,
    dataset_id: UUID,
    limit: int,
    offset: int,
    kind: str | None = None,
    filters: ActivityFilters | None = None,
) -> dict[str, Any]:
    """Return one page of activity for a dataset, newest first.

    ``kind`` (or ``filters.kind``) narrows the page to one of ``ACTION_KINDS``;
    ``filters.action`` to a single action. Anything else means all.
    """
    if filters is None:
        filters = ActivityFilters(kind=kind)
    params: dict[str, Any] = {"dataset_id": str(dataset_id)}
    list_sql, count_sql = _statements(filters, params)
    async with _audit_engine().connect() as conn:
        total = (await conn.execute(count_sql, params)).scalar_one()
        rows = (
            await conn.execute(
                list_sql, {**params, "limit": limit, "offset": offset}
            )
        ).mappings().all()

    actor_ids = {u for u in (_as_uuid(r["actor_id"]) for r in rows) if u}
    names = await _user_names(session, actor_ids)
    items = [activity_item(r, names, dataset_id) for r in rows]

    return {
        "dataset_id": str(dataset_id),
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "kind": filters.kind if filters.kind in ACTION_KINDS else "all",
        "action": filters.action if filters.action in ACTION_LABELS else None,
        "items": items,
    }


async def get_dataset_activity_actors(
    session: AsyncSession, dataset_id: UUID
) -> dict[str, Any]:
    """People who appear in a dataset's log, for the "Person" filter."""
    params: dict[str, Any] = {"dataset_id": str(dataset_id)}
    sql = text(
        "SELECT a.actor_id, COUNT(*) AS n"
        + _EVENTS_FROM
        + " GROUP BY a.actor_id ORDER BY n DESC"
    )
    async with _audit_engine().connect() as conn:
        rows = (await conn.execute(sql, params)).mappings().all()

    actor_ids = {u for u in (_as_uuid(r["actor_id"]) for r in rows) if u}
    names = await _user_names(session, actor_ids)
    people = []
    has_anonymous = False
    for r in rows:
        actor_id = str(r["actor_id"])
        if actor_id == ANONYMOUS_ACTOR:
            has_anonymous = True
            continue
        if actor_id in names:
            people.append({"id": actor_id, "name": names[actor_id], "count": int(r["n"])})
    people.sort(key=lambda p: (p["name"] or "").lower())
    if has_anonymous:
        people.append(
            {
                "id": ANONYMOUS_ACTOR,
                "name": f"{ANONYMOUS_LABEL} (download form)",
                "count": next(
                    int(r["n"]) for r in rows if str(r["actor_id"]) == ANONYMOUS_ACTOR
                ),
            }
        )
    return {"dataset_id": str(dataset_id), "actors": people}


def action_options() -> list[dict[str, str]]:
    """Actions offered in the "Type" filter (views are not listed)."""
    return [
        {"value": key, "label": label}
        for key, label in ACTION_LABELS.items()
        if key != "dataset.viewed"
    ]
