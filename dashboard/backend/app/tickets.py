"""Ticket store and WhatsApp channel mapping (no HTTP)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from bson import ObjectId
from bson.errors import InvalidId

from app import db
from app.models.ticket import TicketStatus

MERGE_WINDOW = timedelta(minutes=30)
_DONE = [TicketStatus.RESOLVED.value, TicketStatus.CLOSED.value]


class TicketNotFound(Exception):
    """Raised when a ticket id is invalid or does not exist."""


def _oid(ticket_id: str) -> ObjectId:
    try:
        return ObjectId(ticket_id)
    except (InvalidId, TypeError) as exc:
        raise TicketNotFound(ticket_id) from exc


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def resolve_channel(external_id: str) -> dict | None:
    return db.whatsapp_channels_col().find_one({"external_id": external_id})


def upsert_channel(external_id: str, kind: str, project_id: str, discord_channel_id: str) -> dict:
    fields = {"kind": kind, "project_id": project_id, "discord_channel_id": discord_channel_id}
    db.whatsapp_channels_col().update_one(
        {"external_id": external_id},
        {"$set": fields, "$setOnInsert": {"external_id": external_id}},
        upsert=True,
    )
    return resolve_channel(external_id)


def find_open_ticket(project_id: str, source_id: str, reporter_phone: str, now: datetime) -> dict | None:
    cutoff = _aware(now) - MERGE_WINDOW
    docs = db.tickets_col().find(
        {
            "project_id": project_id,
            "source_id": source_id,
            "reporter.phone": reporter_phone,
            "status": {"$nin": _DONE},
        }
    )
    best = None
    for doc in docs:
        last = _aware(doc["last_inbound_at"])
        if last >= cutoff and (best is None or last > _aware(best["last_inbound_at"])):
            best = doc
    return best


def create_ticket(
    project_id: str,
    title: str,
    body: str,
    reporter_phone: str,
    reporter_name: str,
    source_type: str,
    source_id: str,
    wa_message_id: str,
    at: datetime,
) -> dict:
    doc = {
        "project_id": project_id,
        "title": title,
        "body": body,
        "status": TicketStatus.NEW.value,
        "reporter": {"name": reporter_name, "phone": reporter_phone},
        "source_type": source_type,
        "source_id": source_id,
        "whatsapp_message_ids": [wa_message_id],
        "related_order_id": None,
        "reply_drafts": [],
        "history": [{"at": at, "kind": "message", "text": body, "status": None}],
        "last_inbound_at": at,
        "created_at": at,
        "updated_at": at,
    }
    doc["_id"] = db.tickets_col().insert_one(doc).inserted_id
    return doc


def get_ticket(ticket_id: str) -> dict:
    doc = db.tickets_col().find_one({"_id": _oid(ticket_id)})
    if doc is None:
        raise TicketNotFound(ticket_id)
    return doc


def append_message(ticket_id: str, text: str, wa_message_id: str, at: datetime) -> dict:
    oid = _oid(ticket_id)
    res = db.tickets_col().update_one(
        {"_id": oid},
        {
            "$push": {
                "history": {"at": at, "kind": "message", "text": text, "status": None},
                "whatsapp_message_ids": wa_message_id,
            },
            "$set": {"last_inbound_at": at, "updated_at": at},
        },
    )
    if res.matched_count == 0:
        raise TicketNotFound(ticket_id)
    return get_ticket(ticket_id)


def set_status(
    ticket_id: str,
    status: TicketStatus,
    note: str = "",
    related_order_id: str = "",
) -> dict:
    oid = _oid(ticket_id)
    now = datetime.now(UTC)
    status_value = TicketStatus(status).value
    updates: dict = {"status": status_value, "updated_at": now}
    if related_order_id:
        updates["related_order_id"] = related_order_id
    res = db.tickets_col().update_one(
        {"_id": oid},
        {
            "$set": updates,
            "$push": {"history": {"at": now, "kind": "status", "text": note, "status": status_value}},
        },
    )
    if res.matched_count == 0:
        raise TicketNotFound(ticket_id)
    return get_ticket(ticket_id)


def add_note(ticket_id: str, note: str = "", related_order_id: str = "") -> dict:
    """Add one history entry without changing status (note, or order link)."""
    oid = _oid(ticket_id)
    now = datetime.now(UTC)
    updates: dict = {"updated_at": now}
    if related_order_id:
        updates["related_order_id"] = related_order_id
        kind = "link"
        text = note or f"Linked order {related_order_id}"
    else:
        kind = "note"
        text = note
    res = db.tickets_col().update_one(
        {"_id": oid},
        {"$set": updates, "$push": {"history": {"at": now, "kind": kind, "text": text, "status": None}}},
    )
    if res.matched_count == 0:
        raise TicketNotFound(ticket_id)
    return get_ticket(ticket_id)
