from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app import tickets as t
from app.models.ticket import TicketStatus

KEY = "known-test-key"
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def client(mongo, monkeypatch):
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "BRIDGECREW_API_KEY", KEY)
    return TestClient(app)


def _mk(project, n):
    return t.create_ticket(project, "T", "b", "+1", "B", "dm", "s", f"w{n}", datetime.now(UTC))


def test_list_tickets_filters_by_project_and_status(client):
    a = _mk("p1", 1)
    _mk("p1", 2)
    _mk("p2", 3)
    t.set_status(str(a["_id"]), TicketStatus.TRIAGED)
    r = client.get("/api/tickets?project_id=p1", headers=H)
    assert len(r.json()) == 2
    r = client.get("/api/tickets?project_id=p1&status=triaged", headers=H)
    assert [x["id"] for x in r.json()] == [str(a["_id"])]
    r = client.patch(f"/api/tickets/{a['_id']}", json={"status": "closed", "note": "n"}, headers=H)
    assert r.json()["status"] == "closed"
    assert client.get(f"/api/tickets/{a['_id']}", headers=H).status_code == 200


def test_patch_ticket_unknown_id_404(client):
    assert client.patch("/api/tickets/bad", json={"status": "closed"}, headers=H).status_code == 404
    assert client.patch(
        "/api/tickets/507f1f77bcf86cd799439011", json={"status": "closed"}, headers=H
    ).status_code == 404


def test_channels_put_get(client):
    body = {"external_id": "x", "kind": "group", "project_id": "p", "discord_channel_id": "d"}
    assert client.put("/api/whatsapp/channels", json=body, headers=H).status_code == 200
    assert client.put("/api/whatsapp/channels", json=body, headers=H).status_code == 200
    assert len(client.get("/api/whatsapp/channels", headers=H).json()) == 1


def test_endpoints_require_auth(client):
    assert client.get("/api/tickets").status_code == 401
    assert client.patch("/api/tickets/x", json={}).status_code == 401
    assert client.get("/api/whatsapp/channels").status_code == 401
    assert client.put("/api/whatsapp/channels", json={}).status_code == 401
