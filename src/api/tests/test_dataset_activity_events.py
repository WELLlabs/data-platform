"""Dataset activity events reach the audit row written by the middleware."""

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from core.audit_events import (
    current_events,
    record_audit_event,
    reset_events,
    start_events,
)
from middleware import audit as audit_module
from middleware.audit import PortalAuditMiddleware, build_audit_config

DATASET_ID = "11111111-1111-1111-1111-111111111111"
FILE_ID = "22222222-2222-2222-2222-222222222222"


def test_record_outside_a_request_is_a_no_op():
    record_audit_event(
        "file.deleted", dataset_id=DATASET_ID, target_type="file", target_name="a.csv"
    )
    assert current_events() == []


def test_record_inside_a_request_collects_events():
    token = start_events()
    try:
        record_audit_event(
            "file.updated",
            dataset_id=DATASET_ID,
            target_type="file",
            target_id=FILE_ID,
            target_name="  rainfall.csv  ",
            changed=["title", ""],
        )
        record_audit_event("ignored", dataset_id=None, target_type="file")
        events = current_events()
    finally:
        reset_events(token)

    assert events == [
        {
            "action": "file.updated",
            "dataset_id": DATASET_ID,
            "target_type": "file",
            "target_id": FILE_ID,
            "target_name": "rainfall.csv",
            "changed": ["title"],
        }
    ]
    assert current_events() == []


def test_long_names_are_truncated():
    token = start_events()
    try:
        record_audit_event(
            "dataset.updated",
            dataset_id=DATASET_ID,
            target_type="dataset",
            target_name="x" * 400,
        )
        events = current_events()
    finally:
        reset_events(token)
    assert len(events[0]["target_name"]) == 255


class _FakeWriter:
    def __init__(self):
        self.rows = []

    async def write(self, data):
        self.rows.append(data)


class _Passthrough(BaseHTTPMiddleware):
    """Like the portal's own BaseHTTPMiddleware layers: runs the app in a child task."""

    async def dispatch(self, request, call_next):
        return await call_next(request)


def _client(monkeypatch, endpoint):
    async def fake_actor(scope):
        return {"actor_id": "user-1", "actor_type": "tenant_user", "actor_email": None}

    monkeypatch.setattr(audit_module, "resolve_request_actor", fake_actor)
    inner = Starlette(routes=[Route("/act", endpoint, methods=["POST"])])
    inner.add_middleware(_Passthrough)
    middleware = PortalAuditMiddleware(app=inner, config=build_audit_config())
    writer = _FakeWriter()
    middleware._writer = writer
    middleware._initialized = True
    return TestClient(middleware), writer


def test_events_recorded_by_an_endpoint_land_on_the_audit_row(monkeypatch):
    async def endpoint(request):
        record_audit_event(
            "file.deleted",
            dataset_id=DATASET_ID,
            target_type="file",
            target_id=FILE_ID,
            target_name="rainfall.csv",
        )
        record_audit_event(
            "dataset.updated",
            dataset_id=DATASET_ID,
            target_type="dataset",
            target_name="Rainfall",
        )
        return JSONResponse({"ok": True})

    client, writer = _client(monkeypatch, endpoint)
    assert client.post("/act").status_code == 200

    assert len(writer.rows) == 1
    row = writer.rows[0]
    assert row["actor_id"] == "user-1"
    assert row["action"] == "file.deleted"
    assert row["dataset_id"] == DATASET_ID
    assert [e["action"] for e in row["extra_metadata"]["events"]] == [
        "file.deleted",
        "dataset.updated",
    ]


def test_dataset_id_in_the_query_string_is_stored_on_the_row(monkeypatch):
    async def endpoint(request):
        return JSONResponse({"ok": True})

    client, writer = _client(monkeypatch, endpoint)
    response = client.post(f"/act?dataset_id={DATASET_ID}")
    assert response.status_code == 200
    assert writer.rows[0]["dataset_id"] == DATASET_ID
    assert writer.rows[0]["query_params"]["dataset_id"] == DATASET_ID


def test_requests_without_events_have_no_action(monkeypatch):
    async def endpoint(request):
        return JSONResponse({"ok": True})

    client, writer = _client(monkeypatch, endpoint)
    client.post("/act")
    assert "action" not in writer.rows[0]
    assert "extra_metadata" not in writer.rows[0]
    assert "dataset_id" not in writer.rows[0]
