from datetime import UTC, datetime, timedelta

import pytest

from app import tickets as t
from app.models.ticket import TicketStatus

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _mk(at=NOW, phone="+1"):
    return t.create_ticket("p", "T", "body", phone, "Bob", "group", "g1", "wamid1", at)


def test_find_open_ticket_matches_within_window(mongo):
    doc = _mk(NOW - timedelta(minutes=10))
    found = t.find_open_ticket("p", "g1", "+1", NOW)
    assert found["_id"] == doc["_id"]
    assert t.find_open_ticket("p", "g1", "+2", NOW) is None


def test_find_open_ticket_ignores_closed_and_stale(mongo):
    _mk(NOW - timedelta(minutes=31))
    assert t.find_open_ticket("p", "g1", "+1", NOW) is None
    doc = _mk(NOW - timedelta(minutes=1), phone="+3")
    t.set_status(str(doc["_id"]), TicketStatus.CLOSED)
    assert t.find_open_ticket("p", "g1", "+3", NOW) is None


def test_set_status_appends_history_with_note(mongo):
    doc = _mk()
    out = t.set_status(str(doc["_id"]), TicketStatus.TRIAGED, note="looked", related_order_id="o1")
    assert out["status"] == "triaged"
    assert out["related_order_id"] == "o1"
    assert out["history"][-1]["text"] == "looked"
    assert out["history"][-1]["status"] == "triaged"
    with pytest.raises(t.TicketNotFound):
        t.set_status("nope", TicketStatus.NEW)


def test_append_message_updates_last_inbound(mongo):
    doc = _mk()
    later = NOW + timedelta(minutes=5)
    out = t.append_message(str(doc["_id"]), "more", "wamid2", later)
    assert len(out["history"]) == 2
    assert out["whatsapp_message_ids"] == ["wamid1", "wamid2"]
    assert out["last_inbound_at"].replace(tzinfo=UTC) == later


def test_upsert_channel_is_idempotent(mongo):
    t.upsert_channel("x", "group", "p", "d1")
    out = t.upsert_channel("x", "group", "p2", "d2")
    assert out["project_id"] == "p2"
    assert mongo["whatsapp_channels"].count_documents({}) == 1
    assert t.resolve_channel("x")["discord_channel_id"] == "d2"
    assert t.resolve_channel("missing") is None


def test_append_message_idempotent_per_wa_message_id(mongo):
    doc = _mk()
    later = NOW + timedelta(minutes=5)
    t.append_message(str(doc["_id"]), "more", "wamid2", later)
    out = t.append_message(str(doc["_id"]), "more", "wamid2", later + timedelta(minutes=1))
    assert len(out["history"]) == 2
    assert out["whatsapp_message_ids"] == ["wamid1", "wamid2"]
    assert out["last_inbound_at"].replace(tzinfo=UTC) == later
    out = t.append_message(str(doc["_id"]), "dup of first", "wamid1", later)
    assert len(out["history"]) == 2


def test_append_message_unknown_ticket_still_raises(mongo):
    with pytest.raises(t.TicketNotFound):
        t.append_message("507f1f77bcf86cd799439011", "x", "w", NOW)
