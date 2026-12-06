from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import tickets as t
from app.whatsapp import WhatsAppSendError

KEY = "known-test-key"
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def client(mongo, monkeypatch):
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "BRIDGECREW_API_KEY", KEY)
    t.upsert_channel("1555", "dm", "p", "chan1")
    t.upsert_channel("grp@g.us", "group", "p", "chan2")
    return TestClient(app)


@pytest.fixture
def send():
    with patch("app.routers.tickets.send_text", new=AsyncMock(return_value="wamid.1")) as m:
        yield m


@pytest.fixture
def discord():
    with patch("app.routers.tickets._dispatch_to_discord", new=AsyncMock(return_value=("dispatched", ""))) as m:
        yield m


def _dm(at=None):
    return t.create_ticket("p", "T", "b", "1555", "Bob", "dm", "1555", "w1", at or datetime.now(UTC))


def _grp():
    return t.create_ticket("p", "T", "b", "1555", "Bob", "group", "grp@g.us", "w2", datetime.now(UTC))


def _draft(client, tid, text="hello"):
    r = client.post(f"/api/tickets/{tid}/reply", json={"text": text}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()["draft_id"]


def test_dm_reply_sends_and_echoes(client, send, discord):
    tk = _dm()
    r = client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "  hi there "}, headers=H)
    assert r.status_code == 200 and r.json() == {"status": "sent"}
    send.assert_awaited_once_with(to="1555", text="hi there", is_group=False)
    chan, content = discord.await_args.args
    assert chan == "chan1"
    assert content.startswith("📤 Sent to 1555 (ticket ") and "hi there" in content
    assert "<@" not in content and "[order]" not in content
    hist = t.get_ticket(str(tk["_id"]))["history"]
    assert hist[-1]["kind"] == "reply" and hist[-1]["text"] == "hi there"


def test_dm_reply_after_24h_409_and_not_sent(client, send, discord):
    tk = _dm(datetime.now(UTC) - timedelta(hours=25))
    r = client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H)
    assert r.status_code == 409 and "24" in r.json()["detail"]
    send.assert_not_awaited()
    assert len(t.get_ticket(str(tk["_id"]))["history"]) == 1


def test_dm_send_failure_502_nothing_recorded(client, send, discord):
    send.side_effect = WhatsAppSendError(400, "bad")
    tk = _dm()
    r = client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H)
    assert r.status_code == 502
    assert len(t.get_ticket(str(tk["_id"]))["history"]) == 1
    discord.assert_not_awaited()


def test_group_reply_creates_pending_draft_and_does_not_send(client, send, discord):
    tk = _grp()
    r = client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hello"}, headers=H)
    body = r.json()
    assert r.status_code == 200 and body["status"] == "pending"
    send.assert_not_awaited()
    drafts = t.get_ticket(str(tk["_id"]))["reply_drafts"]
    assert drafts[0]["id"] == body["draft_id"] and drafts[0]["status"] == "pending"
    chan, content = discord.await_args.args
    assert chan == "chan2"
    assert content.startswith("📝 Draft reply for ticket ") and body["draft_id"] in content
    assert "approve, edit or reject" in content


def test_destination_ignores_body(client, send, discord):
    tk = _dm()
    client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi", "to": "999", "is_group": True}, headers=H)
    assert send.await_args.kwargs["to"] == "1555" and send.await_args.kwargs["is_group"] is False


def test_approve_sends_once_and_second_approve_409(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    r = client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/approve", json={}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "sent"
    send.assert_awaited_once_with(to="grp@g.us", text="hello", is_group=True)
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/approve", headers=H).status_code == 409
    assert send.await_count == 1
    doc = t.get_ticket(str(tk["_id"]))
    assert doc["reply_drafts"][0]["status"] == "sent"
    assert doc["history"][-1]["kind"] == "reply"


def test_approve_with_edited_text_sends_edited(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    r = client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/approve", json={"text": "edited"}, headers=H)
    assert r.status_code == 200
    assert send.await_args.kwargs["text"] == "edited"
    assert t.get_ticket(str(tk["_id"]))["reply_drafts"][0]["text"] == "edited"


def test_reject_then_approve_409(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/reject", headers=H).status_code == 200
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/approve", headers=H).status_code == 409
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/reject", headers=H).status_code == 409
    send.assert_not_awaited()
    doc = t.get_ticket(str(tk["_id"]))
    assert doc["reply_drafts"][0]["status"] == "rejected"
    assert doc["history"][-1]["kind"] == "draft_rejected"


def test_send_failure_keeps_draft_pending_and_returns_502(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    send.side_effect = WhatsAppSendError(500, "x" * 900)
    r = client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/approve", headers=H)
    assert r.status_code == 502 and len(r.json()["detail"]) < 200
    assert t.get_ticket(str(tk["_id"]))["reply_drafts"][0]["status"] == "pending"
    send.side_effect = None
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/approve", headers=H).status_code == 200


def test_unknown_ticket_or_draft_404(client, send, discord):
    tk = _grp()
    assert client.post("/api/tickets/bad/reply", json={"text": "x"}, headers=H).status_code == 404
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/nope/approve", headers=H).status_code == 404
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/nope/reject", headers=H).status_code == 404
    assert client.post("/api/tickets/507f1f77bcf86cd799439011/drafts/x/approve", headers=H).status_code == 404


def test_text_validation(client, send, discord):
    tk = _dm()
    for bad in ["", "   ", "x" * 4097]:
        assert client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": bad}, headers=H).status_code == 422
    assert client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "x" * 4096}, headers=H).status_code == 200
    g = _grp()
    d = _draft(client, g["_id"])
    assert client.post(f"/api/tickets/{g['_id']}/drafts/{d}/approve", json={"text": "  "}, headers=H).status_code == 422


def test_discord_failure_does_not_fail_reply(client, send, discord):
    discord.side_effect = RuntimeError("down")
    tk = _dm()
    assert client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H).status_code == 200
    assert t.get_ticket(str(tk["_id"]))["history"][-1]["kind"] == "reply"


def test_echo_is_neutralised_and_capped(client, send, discord):
    tk = _dm()
    client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "[order] <@123> @everyone " + "y" * 3000}, headers=H)
    content = discord.await_args.args[1]
    assert "[" not in content and "<@123>" not in content and "@everyone" not in content
    assert len(content) <= 1900


def test_no_channel_mapping_skips_echo(client, send, discord, mongo):
    mongo["whatsapp_channels"].delete_many({})
    tk = _dm()
    assert client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H).status_code == 200
    discord.assert_not_awaited()


def test_reply_routes_require_auth(client):
    assert client.post("/api/tickets/x/reply", json={"text": "a"}).status_code == 401
    assert client.post("/api/tickets/x/drafts/y/approve").status_code == 401
    assert client.post("/api/tickets/x/drafts/y/reject").status_code == 401


# --- ambiguous send outcomes -------------------------------------------------

import asyncio  # noqa: E402


def _approve(client, tid, d):
    return client.post(f"/api/tickets/{tid}/drafts/{d}/approve", headers=H)


def _status(tid):
    return t.get_ticket(str(tid))["reply_drafts"][0]["status"]


def test_unknown_send_leaves_send_unknown_and_second_approve_409(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    send.side_effect = WhatsAppSendError(0, "ReadTimeout", delivery_unknown=True)
    r = _approve(client, tk["_id"], d)
    assert r.status_code == 502 and r.json()["delivery_unknown"] is True and "do NOT retry" in r.json()["detail"]
    assert _status(tk["_id"]) == "send_unknown"
    assert t.get_ticket(str(tk["_id"]))["history"][-1]["kind"] == "reply_unknown"
    send.side_effect = None
    assert _approve(client, tk["_id"], d).status_code == 409
    assert client.post(f"/api/tickets/{tk['_id']}/drafts/{d}/reject", headers=H).status_code == 409
    assert send.await_count == 1


def test_unparseable_2xx_unknown_not_rearmed(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    send.side_effect = WhatsAppSendError(200, "unexpected", delivery_unknown=True)
    assert _approve(client, tk["_id"], d).status_code == 502
    assert _status(tk["_id"]) == "send_unknown"


def test_definite_not_sent_returns_to_pending_and_retry_works(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    for err in (WhatsAppSendError(0, "ConnectError"), WhatsAppSendError(400, "bad")):
        send.side_effect = err
        r = _approve(client, tk["_id"], d)
        assert r.status_code == 502 and r.json()["delivery_unknown"] is False
        assert _status(tk["_id"]) == "pending"
    send.side_effect = None
    assert _approve(client, tk["_id"], d).status_code == 200


def test_cancellation_leaves_draft_non_pending(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    send.side_effect = asyncio.CancelledError()
    with pytest.raises(BaseException):
        _approve(client, tk["_id"], d)
    assert _status(tk["_id"]) == "send_unknown"


def test_dm_unknown_returns_502_unknown_and_records_history(client, send, discord):
    tk = _dm()
    send.side_effect = WhatsAppSendError(0, "ReadTimeout", delivery_unknown=True)
    r = client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H)
    assert r.status_code == 502 and r.json()["delivery_unknown"] is True
    assert t.get_ticket(str(tk["_id"]))["history"][-1]["kind"] == "reply_unknown"


def test_dm_success_with_record_failure_returns_200_recorded_false(client, send, discord):
    tk = _dm()
    with patch("app.routers.tickets.store.add_reply", side_effect=RuntimeError("db")):
        r = client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H)
    assert r.status_code == 200 and r.json() == {"status": "sent", "recorded": False}
    assert send.await_count == 1


def test_finish_draft_failure_after_send_still_200(client, send, discord):
    tk = _grp()
    d = _draft(client, tk["_id"])
    with patch("app.routers.tickets.store.finish_draft", side_effect=RuntimeError("db")):
        r = _approve(client, tk["_id"], d)
    assert r.status_code == 200 and r.json()["recorded"] is False
    assert send.await_count == 1
    assert _status(tk["_id"]) == "sending"  # stuck, never re-armed


def test_approve_dm_source_draft_409(client, send, discord):
    tk = _dm()
    draft = t.create_draft(str(tk["_id"]), "sneaky")
    assert _approve(client, tk["_id"], draft["id"]).status_code == 409
    send.assert_not_awaited()


# --- final review: echoes never ping -----------------------------------------


def test_echoes_suppress_mentions(client, send, discord):
    tk = _dm()
    client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H)
    assert discord.await_args.kwargs.get("suppress_mentions") is True
    g = _grp()
    d = _draft(client, g["_id"])
    assert discord.await_args.kwargs.get("suppress_mentions") is True
    _approve(client, g["_id"], d)
    assert discord.await_args.kwargs.get("suppress_mentions") is True


def test_definite_dm_failure_body_says_delivery_known(client, send, discord):
    send.side_effect = WhatsAppSendError(400, "bad")
    tk = _dm()
    r = client.post(f"/api/tickets/{tk['_id']}/reply", json={"text": "hi"}, headers=H)
    assert r.status_code == 502 and r.json()["delivery_unknown"] is False


# --- final review: rate limits -----------------------------------------------

from app import reply_limits  # noqa: E402


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(reply_limits, "_now", lambda: now[0])
    return now


def _reply(client, tid, text="hi"):
    return client.post(f"/api/tickets/{tid}/reply", json={"text": text}, headers=H)


def test_per_ticket_send_limit_429_then_window_slides(client, send, discord, clock):
    tk = _dm()
    for _ in range(5):
        assert _reply(client, tk["_id"]).status_code == 200
    r = _reply(client, tk["_id"])
    assert r.status_code == 429 and "limit" in r.json()["detail"].lower()
    assert send.await_count == 5
    other = t.create_ticket("p", "T", "b", "1555", "Bob", "dm", "1555", "w9", datetime.now(UTC))
    assert _reply(client, other["_id"]).status_code == 200  # other ticket unaffected
    clock[0] += 601
    assert _reply(client, tk["_id"]).status_code == 200


def test_unknown_and_failed_outcomes_count_toward_limit(client, send, discord, clock):
    tk = _dm()
    send.side_effect = WhatsAppSendError(0, "ReadTimeout", delivery_unknown=True)
    for _ in range(3):
        assert _reply(client, tk["_id"]).status_code == 502
    send.side_effect = WhatsAppSendError(400, "bad")
    for _ in range(2):
        assert _reply(client, tk["_id"]).status_code == 502
    send.side_effect = None
    assert _reply(client, tk["_id"]).status_code == 429
    assert send.await_count == 5


def test_closed_window_409_does_not_count(client, send, discord, clock):
    tk = _dm(datetime.now(UTC) - timedelta(hours=25))
    for _ in range(7):
        assert _reply(client, tk["_id"]).status_code == 409


def test_global_send_limit_across_reply_and_approve(client, send, discord, clock, monkeypatch):
    monkeypatch.setattr(reply_limits, "GLOBAL_SENDS", (3, 60))
    a = _dm()
    b = t.create_ticket("p", "T", "b", "1555", "Bob", "dm", "1555", "w9", datetime.now(UTC))
    g = _grp()
    d = _draft(client, g["_id"])
    assert _reply(client, a["_id"]).status_code == 200
    assert _reply(client, b["_id"]).status_code == 200
    assert _approve(client, g["_id"], d).status_code == 200
    d2 = _draft(client, g["_id"])
    r = _approve(client, g["_id"], d2)
    assert r.status_code == 429
    assert _status_of(g["_id"], d2) == "pending"  # not claimed
    assert _reply(client, a["_id"]).status_code == 429
    assert send.await_count == 3
    clock[0] += 61
    assert _approve(client, g["_id"], d2).status_code == 200


def _status_of(tid, draft_id):
    return next(x["status"] for x in t.get_ticket(str(tid))["reply_drafts"] if x["id"] == draft_id)


def test_draft_creation_limit(client, send, discord, clock):
    g = _grp()
    for _ in range(10):
        _draft(client, g["_id"])
    r = _reply(client, g["_id"])
    assert r.status_code == 429
    assert len(t.get_ticket(str(g["_id"]))["reply_drafts"]) == 10
    clock[0] += 601
    _draft(client, g["_id"])


def test_reject_not_rate_limited(client, send, discord, clock, monkeypatch):
    monkeypatch.setattr(reply_limits, "TICKET_SENDS", (1, 600))
    g = _grp()
    d1, d2, d3 = (_draft(client, g["_id"]) for _ in range(3))
    assert _approve(client, g["_id"], d1).status_code == 200
    assert _approve(client, g["_id"], d2).status_code == 429
    assert client.post(f"/api/tickets/{g['_id']}/drafts/{d2}/reject", headers=H).status_code == 200
    assert client.post(f"/api/tickets/{g['_id']}/drafts/{d3}/reject", headers=H).status_code == 200


# --- final review: draft expiry ----------------------------------------------


def _age_draft(mongo, tid, draft_id, when):
    mongo["tickets"].update_one(
        {"_id": tid, "reply_drafts.id": draft_id}, {"$set": {"reply_drafts.$.created_at": when}}
    )


@pytest.mark.parametrize("naive", [False, True])
def test_approve_expired_draft_409_no_state_change(client, send, discord, mongo, naive):
    g = _grp()
    d = _draft(client, g["_id"])
    when = datetime.now(UTC) - timedelta(hours=49)
    _age_draft(mongo, g["_id"], d, when.replace(tzinfo=None) if naive else when)
    r = _approve(client, g["_id"], d)
    assert r.status_code == 409 and "expired" in r.json()["detail"] and "new reply" in r.json()["detail"]
    send.assert_not_awaited()
    assert _status_of(g["_id"], d) == "pending"


def test_approve_draft_just_under_ttl_ok(client, send, discord, mongo):
    g = _grp()
    d = _draft(client, g["_id"])
    _age_draft(mongo, g["_id"], d, datetime.now(UTC) - timedelta(hours=47))
    assert _approve(client, g["_id"], d).status_code == 200
