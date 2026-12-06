import hashlib
import hmac
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import tickets
from app.config import settings
from app.main import app

SECRET = "shh"
URL = "/api/whatsapp/webhook"


@pytest.fixture(autouse=True)
def _cfg(monkeypatch, mongo):
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", SECRET)
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", "vtok")
    monkeypatch.setattr(settings, "DISCORD_CHANNEL_ID", "main-chan")


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def dispatch():
    with patch("app.routers.whatsapp.schedule_dispatch") as m:
        yield m


@pytest.fixture
def notice():
    with patch("app.routers.whatsapp._dispatch_to_discord", new=AsyncMock(return_value=("dispatched", ""))) as m:
        yield m


def _sig(raw: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()


def _payload(msgs, contacts=None):
    return {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {
            "contacts": contacts if contacts is not None else [{"wa_id": "15551234", "profile": {"name": "Ann"}}],
            "messages": msgs,
        }}]}],
    }


def _msg(mid="wamid.1", frm="15551234", text="printer is broken", mtype="text", **extra):
    m = {"id": mid, "from": frm, "timestamp": "1700000000", "type": mtype}
    if mtype == "text":
        m["text"] = {"body": text}
    m.update(extra)
    return m


def _post(client, payload, sig=True):
    raw = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if sig:
        headers["X-Hub-Signature-256"] = _sig(raw)
    return client.post(URL, content=raw, headers=headers)


def _backdate(mongo, wa_id, seconds=120):
    from datetime import UTC, datetime, timedelta

    mongo["whatsapp_messages"].update_one(
        {"wa_message_id": wa_id}, {"$set": {"claimed_at": datetime.now(UTC) - timedelta(seconds=seconds)}}
    )


def _map(external_id="15551234", kind="dm"):
    tickets.upsert_channel(external_id, kind, "proj1", "chan1")


def test_get_verify_echoes_challenge_with_correct_token_else_403(client):
    ok = client.get(URL, params={"hub.mode": "subscribe", "hub.verify_token": "vtok", "hub.challenge": "1234"})
    assert ok.status_code == 200 and ok.text == "1234"
    bad = client.get(URL, params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1234"})
    assert bad.status_code == 403
    wrong_mode = client.get(URL, params={"hub.mode": "x", "hub.verify_token": "vtok", "hub.challenge": "1"})
    assert wrong_mode.status_code == 403


def test_get_verify_403_when_token_unset(client, monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", "")
    r = client.get(URL, params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"})
    assert r.status_code == 403


def test_post_bad_signature_401_and_nothing_stored(client, mongo, dispatch):
    _map()
    raw = json.dumps(_payload([_msg()])).encode()
    r = client.post(URL, content=raw, headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert r.status_code == 401
    assert client.post(URL, content=raw).status_code == 401
    assert mongo["whatsapp_messages"].count_documents({}) == 0
    assert mongo["tickets"].count_documents({}) == 0
    dispatch.assert_not_called()


def test_post_non_ascii_signature_header_401_not_500(client):
    raw = b"{}"
    r = client.post(URL, content=raw, headers={"X-Hub-Signature-256": "sha256=caf\u00e9".encode("utf-8")})
    assert r.status_code == 401


def test_post_503_when_app_secret_unset(client, monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", "")
    r = client.post(URL, content=b"not json", headers={"X-Hub-Signature-256": "sha256=abc"})
    assert r.status_code == 503


def test_text_dm_creates_ticket_and_schedules_dispatch(client, mongo, dispatch):
    _map()
    r = _post(client, _payload([_msg()]))
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    docs = list(mongo["tickets"].find())
    assert len(docs) == 1
    t = docs[0]
    assert t["project_id"] == "proj1"
    assert t["title"] == "printer is broken"
    assert t["reporter"] == {"name": "Ann", "phone": "15551234"}
    assert t["source_type"] == "dm" and t["source_id"] == "15551234"
    dispatch.assert_called_once_with(str(t["_id"]))
    assert mongo["whatsapp_messages"].count_documents({"wa_message_id": "wamid.1"}) == 1


def test_title_truncated_to_80_chars(client, mongo, dispatch):
    _map()
    _post(client, _payload([_msg(text="x" * 200)]))
    t = mongo["tickets"].find_one()
    assert t["title"] == "x" * 80 and t["body"] == "x" * 200


def test_group_message_uses_group_id(client, mongo, dispatch):
    _map("grp@g.us", "group")
    _post(client, _payload([_msg(group_id="grp@g.us")]))
    t = mongo["tickets"].find_one()
    assert t["source_type"] == "group" and t["source_id"] == "grp@g.us"
    assert t["reporter"]["phone"] == "15551234"


def test_duplicate_message_id_creates_one_ticket(client, mongo, dispatch):
    _map()
    payload = _payload([_msg()])
    assert _post(client, payload).status_code == 200
    assert _post(client, payload).status_code == 200
    assert mongo["tickets"].count_documents({}) == 1
    assert dispatch.call_count == 1


def test_second_message_appends_to_open_ticket_and_schedules(client, mongo, dispatch):
    _map()
    _post(client, _payload([_msg("wamid.1", text="first")]))
    _post(client, _payload([_msg("wamid.2", text="second")]))
    docs = list(mongo["tickets"].find())
    assert len(docs) == 1
    assert docs[0]["whatsapp_message_ids"] == ["wamid.1", "wamid.2"]
    assert dispatch.call_count == 2
    assert dispatch.call_args_list[0] == dispatch.call_args_list[1]


def test_unmapped_sender_stores_message_posts_notice_no_ticket(client, mongo, dispatch, notice):
    r = _post(client, _payload([_msg()]))
    assert r.status_code == 200
    assert mongo["whatsapp_messages"].count_documents({}) == 1
    assert mongo["tickets"].count_documents({}) == 0
    dispatch.assert_not_called()
    notice.assert_awaited_once()
    chan, text = notice.await_args.args
    assert chan == "main-chan"
    assert text.startswith("unmapped WhatsApp sender:")
    assert "15551234" in text


def test_unmapped_sender_no_notice_when_channel_unset(client, monkeypatch, dispatch, notice):
    monkeypatch.setattr(settings, "DISCORD_CHANNEL_ID", "")
    assert _post(client, _payload([_msg()])).status_code == 200
    notice.assert_not_awaited()


def test_unmapped_duplicate_does_not_renotify(client, dispatch, notice):
    payload = _payload([_msg()])
    _post(client, payload)
    _post(client, payload)
    assert notice.await_count == 1


def test_non_text_and_emoji_only_store_without_ticket(client, mongo, dispatch, notice):
    _map()
    msgs = [
        _msg("wamid.img", mtype="image", image={"id": "x"}),
        _msg("wamid.emoji", text="\U0001F44D"),
    ]
    assert _post(client, _payload(msgs)).status_code == 200
    assert mongo["whatsapp_messages"].count_documents({}) == 2
    assert mongo["tickets"].count_documents({}) == 0
    dispatch.assert_not_called()
    notice.assert_not_awaited()


def test_closed_ticket_not_redispatched_new_ticket_created(client, mongo, dispatch):
    _map()
    _post(client, _payload([_msg("wamid.1")]))
    first = mongo["tickets"].find_one()
    from app.models.ticket import TicketStatus
    tickets.set_status(str(first["_id"]), TicketStatus.CLOSED)
    _post(client, _payload([_msg("wamid.2", text="again")]))
    assert mongo["tickets"].count_documents({}) == 2
    assert dispatch.call_count == 2
    assert dispatch.call_args_list[1].args[0] != str(first["_id"])


def test_handling_failure_returns_500_leaves_unprocessed_and_retry_creates_ticket(client, mongo, dispatch):
    _map()
    payload = _payload([_msg()])
    with patch("app.routers.whatsapp.tickets.create_ticket", side_effect=RuntimeError("mongo down")):
        r = _post(client, payload)
    assert r.status_code == 500
    row = mongo["whatsapp_messages"].find_one({"wa_message_id": "wamid.1"})
    assert row["processed"] is False
    assert mongo["tickets"].count_documents({}) == 0
    dispatch.assert_not_called()
    assert _post(client, payload).status_code == 200
    assert mongo["tickets"].count_documents({}) == 1
    assert dispatch.call_count == 1
    assert mongo["whatsapp_messages"].find_one({"wa_message_id": "wamid.1"})["processed"] is True
    assert _post(client, payload).status_code == 200
    assert mongo["tickets"].count_documents({}) == 1


def test_batch_partial_failure_500_then_retry_completes_without_duplicates(client, mongo, dispatch):
    _map()
    _map("15559999")
    payload = _payload(
        [_msg("wamid.A", text="alpha"), _msg("wamid.B", frm="15559999", text="beta")],
        contacts=[{"wa_id": "15551234", "profile": {"name": "Ann"}}, {"wa_id": "15559999", "profile": {"name": "Bo"}}],
    )
    real = tickets.create_ticket

    def flaky(**kw):
        if kw["wa_message_id"] == "wamid.B":
            raise RuntimeError("boom")
        return real(**kw)

    with patch("app.routers.whatsapp.tickets.create_ticket", side_effect=flaky):
        assert _post(client, payload).status_code == 500
    assert mongo["tickets"].count_documents({}) == 1
    assert _post(client, payload).status_code == 200
    assert mongo["tickets"].count_documents({}) == 2
    assert mongo["tickets"].count_documents({"title": "alpha"}) == 1
    assert mongo["tickets"].count_documents({"title": "beta"}) == 1


def test_unparseable_json_with_valid_signature_returns_200(client, mongo):
    raw = b"{not json"
    r = client.post(URL, content=raw, headers={"X-Hub-Signature-256": _sig(raw)})
    assert r.status_code == 200


def test_notice_failure_does_not_cause_500(client, mongo, dispatch):
    with patch("app.routers.whatsapp._dispatch_to_discord", new=AsyncMock(side_effect=RuntimeError("discord"))):
        assert _post(client, _payload([_msg()])).status_code == 200
    assert mongo["whatsapp_messages"].count_documents({}) == 1


def test_duplicate_within_ttl_of_inflight_claim_is_skipped(client, mongo, dispatch):
    from datetime import UTC, datetime

    _map()
    now = datetime.now(UTC)
    # fresh unprocessed claim held by another in-flight delivery
    mongo["whatsapp_messages"].insert_one(
        {"wa_message_id": "wamid.1", "processed": False, "claimed_at": now, "stored_at": now}
    )
    assert _post(client, _payload([_msg()])).status_code == 200
    assert mongo["tickets"].count_documents({}) == 0
    assert mongo["whatsapp_messages"].find_one()["processed"] is False


def test_failure_then_immediate_retry_creates_ticket_exactly_once(client, mongo, dispatch):
    _map()
    payload = _payload([_msg()])
    with patch("app.routers.whatsapp.tickets.create_ticket", side_effect=RuntimeError("down")):
        assert _post(client, payload).status_code == 500
    assert _post(client, payload).status_code == 200  # no backdating
    assert mongo["tickets"].count_documents({}) == 1
    assert dispatch.call_count == 1
    assert _post(client, payload).status_code == 200
    assert mongo["tickets"].count_documents({}) == 1


def test_processed_row_is_always_skipped_even_when_old(client, mongo, dispatch):
    _map()
    payload = _payload([_msg()])
    _post(client, payload)
    _backdate(mongo, "wamid.1", seconds=3600)
    assert _post(client, payload).status_code == 200
    assert mongo["tickets"].count_documents({}) == 1
    assert dispatch.call_count == 1


def test_failure_when_mongo_delete_would_fail_is_moot_no_delete_used(client, mongo, dispatch):
    _map()
    payload = _payload([_msg()])
    with patch("app.routers.whatsapp.tickets.create_ticket", side_effect=RuntimeError("down")):
        assert _post(client, payload).status_code == 500
    assert mongo["whatsapp_messages"].count_documents({"wa_message_id": "wamid.1"}) == 1
