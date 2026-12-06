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


def test_patch_note_only_adds_one_note_entry(client):
    a = _mk("p", 1)
    n = len(a["history"])
    r = client.patch(f"/api/tickets/{a['_id']}", json={"note": "hi"}, headers=H).json()
    assert r["status"] == "new" and len(r["history"]) == n + 1
    assert r["history"][-1]["kind"] == "note" and r["history"][-1]["status"] is None


def test_patch_related_order_only_adds_one_link_entry(client):
    a = _mk("p", 1)
    n = len(a["history"])
    r = client.patch(f"/api/tickets/{a['_id']}", json={"related_order_id": "o9"}, headers=H).json()
    assert r["related_order_id"] == "o9" and r["status"] == "new"
    assert len(r["history"]) == n + 1 and r["history"][-1]["kind"] == "link"
    assert "o9" in r["history"][-1]["text"]


def test_patch_status_adds_exactly_one_entry(client):
    a = _mk("p", 1)
    n = len(a["history"])
    r = client.patch(f"/api/tickets/{a['_id']}", json={"status": "triaged"}, headers=H).json()
    assert len(r["history"]) == n + 1 and r["history"][-1]["status"] == "triaged"
    assert r["reply_drafts"] == []


def test_channel_kind_must_be_group_or_dm(client):
    body = {"external_id": "x", "kind": "bogus", "project_id": "p", "discord_channel_id": "d"}
    assert client.put("/api/whatsapp/channels", json=body, headers=H).status_code == 422


def test_list_tickets_sorted_by_updated_at_desc(client, mongo):
    a = _mk("p1", 1)
    b = _mk("p1", 2)
    c = _mk("p1", 3)
    t.add_note(str(a["_id"]), "touch")  # a now most recently updated
    ids = [x["id"] for x in client.get("/api/tickets", headers=H).json()]
    assert ids[0] == str(a["_id"])
    assert set(ids) == {str(a["_id"]), str(b["_id"]), str(c["_id"])}


def test_ticket_response_datetimes_end_with_z(client):
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    a = t.create_ticket("p", "T", "b", "+1", "B", "group", "s", "w1", at)
    tid = str(a["_id"])
    t.create_draft(tid, "draft")
    one = client.get(f"/api/tickets/{tid}", headers=H).json()
    (listed,) = client.get("/api/tickets", headers=H).json()
    patched = client.patch(f"/api/tickets/{tid}", json={"note": "n"}, headers=H).json()
    for body in (one, listed, patched):
        for value in (
            body["created_at"],
            body["updated_at"],
            body["last_inbound_at"],
            body["history"][0]["at"],
            body["reply_drafts"][0]["created_at"],
        ):
            assert value.endswith("Z"), value
        assert body["created_at"] == "2026-01-02T03:04:05Z"
        assert body["history"][0]["at"] == "2026-01-02T03:04:05Z"
