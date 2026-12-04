"""Activity log filters and how anonymous downloads are shown."""

from datetime import datetime, timezone
from uuid import uuid4

from services.dataset_activity import (
    ACTION_KINDS,
    ActivityFilters,
    _like,
    _statements,
    action_options,
    activity_item,
)


def test_one_action_overrides_the_group():
    assert ActivityFilters(kind="edits", action="file.downloaded").actions() == [
        "file.downloaded"
    ]
    assert ActivityFilters(kind="owners").actions() == list(ACTION_KINDS["owners"])
    assert ActivityFilters(kind="all", action="nonsense").actions() is None


def test_filters_add_their_conditions_and_parameters():
    params = {"dataset_id": "d"}
    since = datetime(2026, 11, 1, tzinfo=timezone.utc)
    list_sql, count_sql = _statements(
        ActivityFilters(
            kind="downloads",
            actor="anonymous",
            since=since,
            until=datetime(2026, 12, 1, tzinfo=timezone.utc),
            q="50%_off",
        ),
        params,
    )
    sql = str(list_sql)
    assert "a.actor_id = :actor_id" in sql
    assert "a.created_at >= :since" in sql
    assert "a.created_at < :until" in sql
    assert "'requester' ->> 'organisation' ILIKE :q" in sql
    assert params["actor_id"] == "anonymous"
    assert params["since"] == since
    assert params["actions"] == ["dataset.downloaded", "file.downloaded"]
    assert params["q"] == "%50\\%\\_off%"
    assert "COUNT(*)" in str(count_sql)


def test_no_filters_mean_no_extra_conditions():
    params = {"dataset_id": "d"}
    sql = str(_statements(ActivityFilters(), params)[0])
    assert ":actor_id" not in sql and ":q" not in sql and ":actions" not in sql
    assert set(params) == {"dataset_id"}


def test_like_escapes_wildcards():
    assert _like("a_b%c\\") == "%a\\_b\\%c\\\\%"


def _row(actor_id, event):
    return {
        "id": 7,
        "ord": 1,
        "actor_id": actor_id,
        "actor_email": None,
        "created_at": datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc),
        "method": "GET",
        "path": "/download_url",
        "event": event,
        "action": event.get("action"),
    }


def test_anonymous_download_shows_the_form_details():
    event = {
        "action": "file.downloaded",
        "target_type": "file",
        "target_name": "rain.csv",
        "requester": {
            "name": "Asha Rao",
            "email": "asha@example.org",
            "organisation": "Example Trust",
            "purpose": "Study",
        },
    }
    item = activity_item(_row("anonymous", event), {}, uuid4())
    assert item["user_name"] == "Asha Rao"
    assert item["user_id"] is None
    assert item["signed_in"] is False
    assert item["requester"]["organisation"] == "Example Trust"
    assert item["action_label"] == "Downloaded file"


def test_signed_in_entries_have_no_form_details():
    uid = str(uuid4())
    event = {"action": "file.cloud_native_deleted", "target_type": "file", "target_name": "dem.tif"}
    item = activity_item(_row(uid, event), {uid: "Ravi K"}, uuid4())
    assert item["user_name"] == "Ravi K"
    assert item["requester"] is None
    assert item["action_label"] == "Removed cloud-optimised copy"


def test_views_are_not_offered_as_a_filter():
    values = [o["value"] for o in action_options()]
    assert "dataset.viewed" not in values
    assert "file.cloud_native_deleted" in values
