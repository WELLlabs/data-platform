"""The public download form: validation, spending a form, and the log entry."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from core.audit_events import current_events, record_audit_event, reset_events, start_events
from middleware.audit import is_public_download_path
from models.download_request import DownloadRequest
from services.download_request import (
    DownloadRequestCreate,
    requester_details,
    spend_download_request,
)
from tests.fakes import FakeSession

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


class SpendSession(FakeSession):
    def __init__(self, row, rowcount=1):
        super().__init__([SimpleNamespace(rowcount=rowcount)])
        if row is not None:
            self.objects[(DownloadRequest, row.id)] = row


def form(**overrides):
    values = dict(
        id=uuid4(),
        dataset_id=uuid4(),
        file_id=None,
        name="Asha Rao",
        email="asha@example.org",
        organisation="Example Trust",
        purpose="Groundwater study",
        created_at=NOW - timedelta(minutes=5),
        used_at=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def spend(session, request_id, dataset_id, file_id):
    return asyncio.run(
        spend_download_request(session, request_id, dataset_id, file_id, now=NOW)
    )


def test_form_needs_every_field_and_a_real_email():
    ok = DownloadRequestCreate(
        dataset_id=uuid4(),
        name="  Asha Rao ",
        email="asha@example.org",
        organisation="Example Trust",
        purpose="Groundwater study",
    )
    assert ok.name == "Asha Rao"
    with pytest.raises(ValidationError):
        DownloadRequestCreate(
            dataset_id=uuid4(),
            name="Asha",
            email="not-an-email",
            organisation="Example Trust",
            purpose="Study",
        )
    with pytest.raises(ValidationError):
        DownloadRequestCreate(
            name="Asha",
            email="asha@example.org",
            organisation="Example Trust",
            purpose="Study",
        )
    assert DownloadRequestCreate(
        file_id=uuid4(),
        name="Asha",
        email="asha@example.org",
        organisation="Example Trust",
        purpose="Study",
    ).dataset_id is None
    with pytest.raises(ValidationError):
        DownloadRequestCreate(
            dataset_id=uuid4(),
            name="   ",
            email="asha@example.org",
            organisation="Example Trust",
            purpose="Study",
        )


def test_a_valid_form_is_spent_once():
    row = form()
    session = SpendSession(row)
    spent = spend(session, row.id, row.dataset_id, None)
    assert spent.used_at == NOW
    assert session.commits == 1
    assert requester_details(spent)["organisation"] == "Example Trust"


@pytest.mark.parametrize(
    "case",
    ["missing", "unknown", "used", "other_dataset", "other_file", "late", "race"],
)
def test_forms_that_do_not_fit_are_refused(case):
    file_id = uuid4()
    row = form(file_id=file_id)
    request_id, dataset_id, wanted_file = row.id, row.dataset_id, file_id
    rowcount = 1
    if case == "missing":
        request_id = None
    elif case == "unknown":
        request_id = uuid4()
    elif case == "used":
        row.used_at = NOW - timedelta(minutes=1)
    elif case == "other_dataset":
        dataset_id = uuid4()
    elif case == "other_file":
        wanted_file = None  # a file form does not cover the whole dataset
    elif case == "late":
        row.created_at = NOW - timedelta(hours=2)
    elif case == "race":
        rowcount = 0
    with pytest.raises(HTTPException) as err:
        spend(SpendSession(row, rowcount), request_id, dataset_id, wanted_file)
    assert err.value.status_code == 428


def test_download_event_carries_the_form_details():
    token = start_events()
    try:
        record_audit_event(
            "file.downloaded",
            dataset_id=uuid4(),
            target_type="file",
            target_name="rain.csv",
            requester={
                "name": " Asha ",
                "email": "asha@example.org",
                "organisation": "",
                "purpose": "x" * 1500,
            },
        )
        event = current_events()[0]
    finally:
        reset_events(token)
    assert event["requester"]["name"] == "Asha"
    assert "organisation" not in event["requester"]
    assert len(event["requester"]["purpose"]) == 1000


def test_public_download_paths_are_audited_without_a_session():
    assert is_public_download_path("/download_url")
    assert is_public_download_path("/api/download_dataset")
    assert not is_public_download_path("/download_request")
    assert not is_public_download_path("/dataset_info")
