from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import scheduler as sched
from app.routers import orders as orders_router

KEY = "known-test-key"
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def client(mongo, monkeypatch):
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "BRIDGECREW_API_KEY", KEY)
    monkeypatch.setattr(orders_router, "orders_col", lambda: mongo["orders"])
    sched._scheduler = None
    yield TestClient(app)
    sched._scheduler = None


class _Job:
    next_run_time = datetime(2099, 1, 1, 17, 0, tzinfo=UTC)


def test_next_run_comes_from_scheduler_job(client, mongo, monkeypatch):
    a = str(mongo["orders"].insert_one({"name": "a", "enabled": True}).inserted_id)
    mongo["orders"].insert_one({"name": "b", "enabled": True})  # no job
    off = str(mongo["orders"].insert_one({"name": "c", "enabled": False}).inserted_id)
    monkeypatch.setattr(sched, "get_scheduler",
                        lambda: SimpleNamespace(get_job=lambda i: _Job() if i in (a, off) else None))
    out = {o["name"]: o["next_run_at"] for o in client.get("/api/orders", headers=H).json()}
    assert out["a"].startswith("2099-01-01T17:00") and out["a"].endswith("Z")
    assert out["b"] is None and out["c"] is None


def test_pending_job_without_next_run_time_is_null(client, mongo, monkeypatch):
    mongo["orders"].insert_one({"name": "a", "enabled": True})
    monkeypatch.setattr(sched, "get_scheduler", lambda: SimpleNamespace(get_job=lambda i: object()))
    assert client.get("/api/orders", headers=H).json()[0]["next_run_at"] is None
