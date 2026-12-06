import pytest
from fastapi.testclient import TestClient

KEY = "known-test-key"
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def client(mongo, monkeypatch):
    import app.scheduler as sched_module
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "BRIDGECREW_API_KEY", KEY)
    sched_module._scheduler = None
    yield TestClient(app)
    sched_module._scheduler = None


def _make(client, **extra):
    return client.post("/api/tickets", headers=H, json={"project_id": "p1", "title": "T", **extra}).json()


def test_create_stores_feature(client):
    assert _make(client, feature_name="  billing ")["feature_name"] == "billing"


def test_patch_feature_only_keeps_status_and_empty_clears(client):
    tid = _make(client)["id"]
    r = client.patch(f"/api/tickets/{tid}", headers=H, json={"feature_name": "billing"}).json()
    assert (r["feature_name"], r["status"]) == ("billing", "backlog")
    r = client.patch(f"/api/tickets/{tid}", headers=H, json={"note": "x"}).json()
    assert r["feature_name"] == "billing"
    r = client.patch(f"/api/tickets/{tid}", headers=H, json={"feature_name": ""}).json()
    assert r["feature_name"] == ""


@pytest.mark.parametrize("bad", ["a]b", "[order]", "a\nb", "x" * 101])
def test_unsafe_feature_names_rejected(client, bad):
    tid = _make(client)["id"]
    assert client.patch(f"/api/tickets/{tid}", headers=H, json={"feature_name": bad}).status_code == 422


def test_work_order_carries_feature(client, mongo, monkeypatch):
    from app import db, scheduler as sched

    monkeypatch.setattr(db, "orders_col", lambda: mongo["orders"])
    monkeypatch.setattr(sched, "reload_schedules", lambda: None)
    tid = _make(client, feature_name="billing", discord_channel_id="123")["id"]
    r = client.post(f"/api/tickets/{tid}/work", headers=H, json={"run_at": "2099-01-01T09:00"})
    assert r.status_code == 200
    assert mongo["orders"].find_one()["feature_name"] == "billing"
