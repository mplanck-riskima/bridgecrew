"""The one-off maintainer -> order migration, run against an in-memory database."""

import sys
from pathlib import Path

import mongomock
import pytest
from bson import ObjectId

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from migrate_maintainers_to_orders import migrate  # noqa: E402


@pytest.fixture
def db():
    return mongomock.MongoClient()["test"]


def project(db, project_id="p1", channel="chan1"):
    doc = {"project_id": project_id, "name": "Proj"}
    if channel is not None:
        doc["discord_channel_id"] = channel
    db["projects"].insert_one(doc)


def maintainer(db, **over):
    doc = {
        "_id": ObjectId(),
        "project_id": "p1",
        "name": "Daily check",
        "cron_expr": "0 9 * * *",
        "enabled": True,
        "log_sources": "the logs",
        "detection_instructions": "look for errors",
        "fix_instructions": "fix them",
        "log_ttl_days": 7,
        "last_run": None,
        "last_status": "dispatched",
    }
    doc.update(over)
    db["project_maintainers"].insert_one(doc)
    return doc


def test_creates_order_and_disables_maintainer(db):
    project(db)
    m = maintainer(db)
    (result,) = migrate(db)
    assert result.action == "created"
    (order,) = list(db["scheduled_tasks"].find())
    assert order["name"] == "Daily check"
    assert order["project_id"] == "p1"
    assert order["discord_channel_id"] == "chan1"
    assert order["cron_expr"] == "0 9 * * *"
    assert order["enabled"] is True
    assert order["run_at"] is None and order["completed_at"] is None
    assert order["feature_name"] == "" and order["prompt_template_id"] == ""
    assert order["last_status"] == "dispatched"
    # The text app.routers.maintainers._build_prompt produces today, without its trailing marker.
    assert order["prompt"] == (
        "You are the automated maintainer for project Proj.\n\n"
        "Log sources to check:\nthe logs\n\n"
        "How to detect if something went wrong:\nlook for errors\n\n"
        "How to fix issues when found:\nfix them\n\n"
        "Review the logs, apply the detection criteria, fix any issues found, "
        "and report your findings."
    )
    assert order["migrated_from_maintainer"] == str(m["_id"])
    after = db["project_maintainers"].find_one({"_id": m["_id"]})
    assert after["enabled"] is False
    assert after["migrated_to_order"] == str(order["_id"])


def test_skips_project_without_channel_or_missing(db):
    project(db, "p1", channel=None)
    a = maintainer(db, project_id="p1")
    b = maintainer(db, project_id="gone")
    results = migrate(db)
    assert [r.action for r in results] == ["skipped", "skipped"]
    assert all(r.detail for r in results)
    assert db["scheduled_tasks"].count_documents({}) == 0
    for m in (a, b):
        assert db["project_maintainers"].find_one({"_id": m["_id"]})["enabled"] is True


def test_second_run_creates_nothing(db):
    project(db)
    maintainer(db)
    migrate(db)
    results = migrate(db)
    assert db["scheduled_tasks"].count_documents({}) == 1
    assert [r.action for r in results] == ["already-migrated"]


def test_rerun_after_partial_failure_disables_maintainer(db):
    project(db)
    m = maintainer(db)
    db["scheduled_tasks"].insert_one({"name": "x", "migrated_from_maintainer": str(m["_id"])})
    (result,) = migrate(db)
    assert result.action == "already-migrated"
    assert db["scheduled_tasks"].count_documents({}) == 1
    assert db["project_maintainers"].find_one({"_id": m["_id"]})["enabled"] is False


def test_disabled_maintainer_gives_disabled_order_and_sparse_docs_work(db):
    project(db)
    db["project_maintainers"].insert_one(
        {"_id": ObjectId(), "project_id": "p1", "name": "Old", "cron_expr": "0 1 * * *", "enabled": False}
    )
    (result,) = migrate(db)
    assert result.action == "created"
    (order,) = list(db["scheduled_tasks"].find())
    assert order["enabled"] is False
    assert order["last_status"] == "unknown"
    assert order["last_run"] is None


def test_dry_run_writes_nothing(db):
    project(db)
    m = maintainer(db)
    (result,) = migrate(db, dry_run=True)
    assert result.action == "created"
    assert db["scheduled_tasks"].count_documents({}) == 0
    assert "migrated_to_order" not in db["project_maintainers"].find_one({"_id": m["_id"]})
    assert db["project_maintainers"].find_one({"_id": m["_id"]})["enabled"] is True
