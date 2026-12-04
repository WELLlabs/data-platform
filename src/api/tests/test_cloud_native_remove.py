"""Owners and admins can remove the cloud-optimised copy of a file."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from services.formats import STATUS_AVAILABLE, STATUS_PROCESSING, STATUS_REMOVED
from services.visualization import VisualizationService
from tests.fakes import FakeResult, FakeSession


class Storage:
    def __init__(self, fail=()):
        self.deleted = []
        self.fail = set(fail)

    async def delete_object(self, key):
        if key in self.fail:
            raise RuntimeError("s3 down")
        self.deleted.append(key)
        return True


class Service(VisualizationService):
    def __init__(self, rows, storage):
        super().__init__(FakeSession(), storage)
        self.rows = rows

    async def _rows(self, native_file_id, include_removed=False):
        return [r for r in self.rows if include_removed or r.status != STATUS_REMOVED]


def upload():
    return SimpleNamespace(file_id=uuid4(), file_key="uploads/area.gpkg")


def record(key, status=STATUS_AVAILABLE):
    return SimpleNamespace(
        cloud_file_id=uuid4(),
        file_key=key,
        status=status,
        created_on=datetime.now(timezone.utc),
    )


def test_copy_is_deleted_and_the_upload_kept():
    f = upload()
    copy = record("converted/area.fgb")
    old = record("converted/old.fgb", STATUS_PROCESSING)
    old.created_on = datetime(2026, 1, 1, tzinfo=timezone.utc)  # stale attempt
    storage = Storage()
    svc = Service([copy, old], storage)

    result = asyncio.run(svc.remove_cloud_native(f))

    assert storage.deleted == ["converted/area.fgb", "converted/old.fgb"]
    assert f.file_key not in storage.deleted
    assert copy.status == STATUS_REMOVED and old.status == STATUS_REMOVED
    assert result["removed_copies"] == 2 and result["failed_objects"] == 0


def test_refused_while_a_copy_is_being_made():
    f = upload()
    svc = Service([record("", STATUS_PROCESSING)], Storage())
    with pytest.raises(HTTPException) as err:
        asyncio.run(svc.remove_cloud_native(f))
    assert err.value.status_code == 409


def test_an_upload_that_is_already_cloud_optimised_has_nothing_to_remove():
    f = upload()
    own = record(f.file_key)
    storage = Storage()
    with pytest.raises(HTTPException) as err:
        asyncio.run(Service([own], storage).remove_cloud_native(f))
    assert err.value.status_code == 404
    assert "uploaded in a cloud-optimised format" in err.value.detail
    assert storage.deleted == [] and own.status == STATUS_AVAILABLE


def test_no_copy_at_all():
    with pytest.raises(HTTPException) as err:
        asyncio.run(Service([], Storage()).remove_cloud_native(upload()))
    assert err.value.status_code == 404


def test_storage_errors_are_counted_not_raised():
    f = upload()
    copy = record("converted/area.fgb")
    result = asyncio.run(
        Service([copy], Storage(fail={"converted/area.fgb"})).remove_cloud_native(f)
    )
    assert result["failed_objects"] == 1
    assert copy.status == STATUS_REMOVED


def test_files_with_copies_skips_uploads_that_point_at_themselves():
    a, b = upload(), upload()
    b.file_key = "uploads/b.fgb"
    session = FakeSession(
        [FakeResult([(a.file_id, "converted/a.fgb"), (b.file_id, "uploads/b.fgb")])]
    )
    svc = VisualizationService(session, None)
    assert asyncio.run(svc.files_with_copies([a, b])) == {a.file_id}
