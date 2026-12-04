"""Dataset activity events attached to the current request's audit row.

fastapi-audit writes one ``audit_logs`` row per HTTP request, but the row only
holds the method and path. Request bodies are not captured, so the row alone
cannot say which dataset or file an edit touched. Code that completes a
user-facing action calls ``record_audit_event`` after its commit, and
``PortalAuditMiddleware`` copies the events into ``audit_logs.action``,
``audit_logs.dataset_id``, and ``audit_logs.extra_metadata["events"]``. The
dataset page reads them back as its activity log.

Outside an audited request (Celery tasks, scripts, tests) the call does nothing.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any, Iterable
from uuid import UUID

_MAX_NAME = 255
_MAX_LONG = 1000

_events: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "portal_audit_events", default=None
)


def start_events() -> Token:
    """Begin collecting events for one request. Returns a reset token."""
    return _events.set([])


def reset_events(token: Token) -> None:
    _events.reset(token)


def current_events() -> list[dict[str, Any]]:
    events = _events.get()
    return list(events) if events else []


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:_MAX_NAME] if text else None


def _long_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:_MAX_LONG] if text else None


def record_audit_event(
    action: str,
    *,
    dataset_id: UUID | str | None,
    target_type: str,
    target_id: UUID | str | None = None,
    target_name: str | None = None,
    changed: Iterable[str] | None = None,
    requester: dict[str, Any] | None = None,
) -> None:
    """Attach a dataset activity event to the current request.

    Args:
        action: Dotted action name, e.g. ``"file.deleted"``.
        dataset_id: Dataset the action belongs to; the activity log filters on it.
        target_type: ``"dataset"``, ``"file"`` or ``"owner"``.
        target_id: ID of the object acted on.
        target_name: Display name of the object at the time of the action.
        changed: Field names that an edit changed.
        requester: Name, email, organisation and purpose given on the public
            download form by someone who is not signed in.
    """
    events = _events.get()
    if events is None or dataset_id is None:
        return
    event: dict[str, Any] = {
        "action": action,
        "dataset_id": str(dataset_id),
        "target_type": target_type,
        "target_id": _text(target_id),
        "target_name": _text(target_name),
    }
    changed_list = [c for c in (changed or []) if c]
    if changed_list:
        event["changed"] = changed_list
    if requester:
        details = {
            key: _text(requester.get(key))
            for key in ("name", "email", "organisation")
        }
        details["purpose"] = _long_text(requester.get("purpose"))
        event["requester"] = {k: v for k, v in details.items() if v}
    events.append(event)
