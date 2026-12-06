import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import ticket_dispatch
from app import tickets as t

KEY = "known-test-key"
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def client(mongo, monkeypatch):
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "BRIDGECREW_API_KEY", KEY)
    return TestClient(app)


def _post(client, **over):
    body = {"project_id": "p1", "title": "Fix login", "description": "It breaks", "discord_channel_id": "c1", "reporter_name": "max"}
    body.update(over)
    return client.post("/api/tickets", json=body, headers=H)


def test_post_ticket_creates_backlog_discord_ticket(client):
    r = _post(client)
    assert r.status_code == 201
    d = r.json()
    assert d["id"]
    assert d["status"] == "backlog"
    assert d["source_type"] == "discord"
    assert d["source_id"] == "c1"
    assert d["discord_channel_id"] == "c1"
    assert d["created_by"] == "max"
    assert d["title"] == "Fix login"
    assert d["body"] == "It breaks"
    assert d["whatsapp_message_ids"] == []
    assert d["reporter"] == {"name": "max", "phone": ""}
    assert len(d["history"]) == 1
    assert d["history"][0]["kind"] == "created"
    assert d["history"][0]["text"] == "Fix login"


def test_post_ticket_empty_description_body_falls_back_to_title(client):
    d = _post(client, description="", discord_channel_id="").json()
    assert d["body"] == "Fix login"
    assert d["source_id"] == ""


def test_post_ticket_validation(client):
    assert _post(client, title="").status_code == 422
    assert _post(client, title="   ").status_code == 422
    assert _post(client, title="x" * 121).status_code == 422
    assert _post(client, title="x" * 120).status_code == 201
    assert _post(client, description="x" * 4001).status_code == 422
    assert _post(client, project_id="").status_code == 422
    body = {"title": "t"}
    assert client.post("/api/tickets", json=body, headers=H).status_code == 422


def test_post_ticket_requires_auth(client):
    r = client.post("/api/tickets", json={"project_id": "p", "title": "t"})
    assert r.status_code == 401


def _discord(project="p1"):
    return t.create_discord_ticket(project, "T", "D", "c1", "max")


def test_tickets_needing_dispatch_ignores_backlog_and_discord(client, mongo):
    d = _discord()
    wa = t.create_ticket("p1", "W", "b", "+1", "B", "dm", "s", "w1", datetime.now(UTC))
    # a discord-source ticket with a non-backlog status is still excluded
    d2 = _discord()
    t.set_status(str(d2["_id"]), "triaged")
    ids = {str(x["_id"]) for x in t.tickets_needing_dispatch()}
    assert str(wa["_id"]) in ids
    assert str(d["_id"]) not in ids
    assert str(d2["_id"]) not in ids


def test_tickets_needing_dispatch_ignores_whatsapp_backlog(client, mongo):
    wa = t.create_ticket("p1", "W", "b", "+1", "B", "dm", "s", "w1", datetime.now(UTC))
    t.set_status(str(wa["_id"]), "backlog")
    assert str(wa["_id"]) not in {str(x["_id"]) for x in t.tickets_needing_dispatch()}


@pytest.mark.asyncio
async def test_dispatch_now_skips_discord_ticket(client):
    d = _discord()
    with patch("app.ticket_dispatch._dispatch_to_discord", new=AsyncMock(return_value=("dispatched", ""))) as m, patch(
        "app.ticket_dispatch._get_bot_id", new=AsyncMock(return_value="1")
    ):
        assert await ticket_dispatch.dispatch_now(str(d["_id"])) == "skipped"
        m.assert_not_awaited()


@pytest.mark.asyncio
async def test_schedule_dispatch_ignores_discord_ticket(client):
    d = _discord()
    ticket_dispatch.schedule_dispatch(str(d["_id"]))
    assert str(d["_id"]) not in ticket_dispatch._pending
    wa = t.create_ticket("p1", "W", "b", "+1", "B", "dm", "s", "w1", datetime.now(UTC))
    t.set_status(str(wa["_id"]), "backlog")
    ticket_dispatch.schedule_dispatch(str(wa["_id"]))
    assert str(wa["_id"]) not in ticket_dispatch._pending
    await asyncio.sleep(0)


def test_reply_and_draft_routes_409_for_discord_ticket(client):
    tid = str(_discord()["_id"])
    for path, body in [
        (f"/api/tickets/{tid}/reply", {"text": "hi"}),
        (f"/api/tickets/{tid}/drafts/x/approve", {}),
        (f"/api/tickets/{tid}/drafts/x/reject", None),
    ]:
        r = client.post(path, json=body, headers=H) if body is not None else client.post(path, headers=H)
        assert r.status_code == 409, path
        assert r.json()["detail"] == "Discord-created tickets have no WhatsApp contact"


def test_list_tickets_filter_backlog(client):
    d = _discord()
    t.create_ticket("p1", "W", "b", "+1", "B", "dm", "s", "w1", datetime.now(UTC))
    r = client.get("/api/tickets?status=backlog", headers=H).json()
    assert [x["id"] for x in r] == [str(d["_id"])]
