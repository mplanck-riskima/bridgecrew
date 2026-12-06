"""Ticket store and WhatsApp channel mapping (no HTTP)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from bson import ObjectId
from bson.errors import InvalidId

from app import db
from app.models.ticket import NO_WHATSAPP_SOURCES, TicketStatus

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
            "source_type": {"$nin": list(NO_WHATSAPP_SOURCES)},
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


def create_discord_ticket(
    project_id: str,
    title: str,
    description: str,
    discord_channel_id: str,
    reporter_name: str,
    feature_name: str = "",
) -> dict:
    """Create a backlog ticket from Discord; never dispatched (no WhatsApp contact)."""
    now = datetime.now(UTC)
    doc = {
        "project_id": project_id,
        "title": title,
        "body": description or title,
        "status": TicketStatus.BACKLOG.value,
        "reporter": {"name": reporter_name, "phone": ""},
        "source_type": "discord",
        "source_id": discord_channel_id or "",
        "discord_channel_id": discord_channel_id or "",
        "created_by": reporter_name,
        "feature_name": feature_name,
        "whatsapp_message_ids": [],
        "related_order_id": None,
        "reply_drafts": [],
        "history": [{"at": now, "kind": "created", "text": title, "status": None}],
        "last_inbound_at": now,
        "created_at": now,
        "updated_at": now,
    }
    doc["_id"] = db.tickets_col().insert_one(doc).inserted_id
    return doc


REPEAT_HISTORY = 100  # repeat entries kept per ticket; other history is never trimmed
REPEAT_TEXT = 500


def _trim_repeats(oid: ObjectId) -> None:
    history = db.tickets_col().find_one({"_id": oid}).get("history") or []
    repeats = [h for h in history if h.get("kind") == "repeat"]
    if len(repeats) > REPEAT_HISTORY:
        # By id, not timestamp: several entries can share a clock reading
        dropped = [h["id"] for h in repeats[:-REPEAT_HISTORY]]
        db.tickets_col().update_one({"_id": oid}, {"$pull": {"history": {"id": {"$in": dropped}}}})


def create_external_ticket(
    project_id: str,
    title: str,
    description: str,
    source: str,
    external_ref: str,
    feature_name: str,
) -> tuple[dict, bool]:
    """File a backlog ticket for an outside system. Returns (ticket, created).

    A repeat of an unfinished ticket's external_ref is noted on it instead.
    """
    now = datetime.now(UTC)
    if external_ref:
        existing = db.tickets_col().find_one(
            {
                "project_id": project_id,
                "source_type": "external",
                "source_id": source,
                "external_ref": external_ref,
                "status": {"$nin": _DONE},
            }
        )
        if existing is not None:
            entry = {"id": str(ObjectId()), "at": now, "kind": "repeat", "text": (description or title)[:REPEAT_TEXT], "status": None}
            db.tickets_col().update_one(
                {"_id": existing["_id"]},
                {"$set": {"updated_at": now}, "$push": {"history": entry}},
            )
            _trim_repeats(existing["_id"])
            return existing, False
    doc = {
        "project_id": project_id,
        "title": title,
        "body": description or title,
        "status": TicketStatus.BACKLOG.value,
        "reporter": {"name": source, "phone": ""},
        "source_type": "external",
        "source_id": source,
        "external_ref": external_ref,
        "discord_channel_id": "",
        "created_by": source,
        "feature_name": feature_name,
        "whatsapp_message_ids": [],
        "related_order_id": None,
        "reply_drafts": [],
        "history": [{"at": now, "kind": "created", "text": title, "status": None}],
        "last_inbound_at": now,
        "created_at": now,
        "updated_at": now,
    }
    doc["_id"] = db.tickets_col().insert_one(doc).inserted_id
    return doc, True


def set_feature(ticket_id: str, feature_name: str) -> dict:
    """Set or clear ("") a ticket's feature. Status and history are untouched."""
    res = db.tickets_col().update_one(
        {"_id": _oid(ticket_id)},
        {"$set": {"feature_name": feature_name, "updated_at": datetime.now(UTC)}},
    )
    if res.matched_count == 0:
        raise TicketNotFound(ticket_id)
    return get_ticket(ticket_id)


def get_ticket(ticket_id: str) -> dict:
    doc = db.tickets_col().find_one({"_id": _oid(ticket_id)})
    if doc is None:
        raise TicketNotFound(ticket_id)
    return doc


def append_message(ticket_id: str, text: str, wa_message_id: str, at: datetime) -> dict:
    """Append an inbound message; idempotent per wa_message_id (a redelivery is a no-op)."""
    oid = _oid(ticket_id)
    db.tickets_col().update_one(
        {"_id": oid, "whatsapp_message_ids": {"$ne": wa_message_id}},
        {
            "$push": {
                "history": {"at": at, "kind": "message", "text": text, "status": None},
                "whatsapp_message_ids": wa_message_id,
            },
            "$set": {"last_inbound_at": at, "updated_at": at},
        },
    )
    return get_ticket(ticket_id)  # raises TicketNotFound when nothing matched because it is missing


def mark_dispatched(ticket_id: str, watermark: datetime) -> None:
    """Record that client messages up to `watermark` (their timestamps) were dispatched."""
    db.tickets_col().update_one({"_id": _oid(ticket_id)}, {"$set": {"last_dispatched_at": watermark}})


def tickets_needing_dispatch() -> list[dict]:
    """Open tickets never dispatched, or with an inbound message newer than the last dispatch."""
    out = []
    query = {"status": {"$nin": _DONE + [TicketStatus.BACKLOG.value]}, "source_type": {"$nin": list(NO_WHATSAPP_SOURCES)}}
    for doc in db.tickets_col().find(query):
        last = doc.get("last_dispatched_at")
        if last is None or _aware(doc["last_inbound_at"]) > _aware(last):
            out.append(doc)
    return out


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


# ---------------------------------------------------------------------------
# On-demand work (POST /tickets/{id}/work)
# ---------------------------------------------------------------------------


class TicketBusy(Exception):
    """Ticket is already in_progress with a linked order (and rework not allowed)."""


class TicketDone(Exception):
    """Ticket is resolved/closed; it cannot be worked."""


def _project_channel(project_id: str) -> str:
    if not project_id:
        return ""
    project = db.projects_col().find_one({"project_id": project_id}) or {}
    return project.get("discord_channel_id") or ""


def resolve_work_channel(ticket: dict, override: str = "") -> str | None:
    """Discord channel to post a work order to; first non-empty wins.

    Discord/dashboard tickets: override -> project's discord_channel_id (so a
    recreated thread wins over a stale stored id) -> ticket.discord_channel_id.
    WhatsApp tickets: override -> ticket.discord_channel_id -> mapping for
    source_id -> project's discord_channel_id.
    Both then: newest whatsapp_channels mapping for the project -> newest ticket
    of the project with a discord_channel_id -> None.
    """
    if (override or "").strip():
        return override.strip()
    if ticket.get("source_type") in NO_WHATSAPP_SOURCES:
        channel = _project_channel(ticket.get("project_id")) or ticket.get("discord_channel_id")
    else:
        channel = ticket.get("discord_channel_id")
        if not channel and ticket.get("source_id"):
            channel = (resolve_channel(ticket["source_id"]) or {}).get("discord_channel_id")
        channel = channel or _project_channel(ticket.get("project_id"))
    if channel:
        return channel
    project_id = ticket.get("project_id")
    if not project_id:
        return None
    has_channel = {"discord_channel_id": {"$nin": [None, ""]}}
    for doc in db.whatsapp_channels_col().find({"project_id": project_id, **has_channel}).sort("_id", -1).limit(1):
        return doc["discord_channel_id"]
    for doc in db.tickets_col().find({"project_id": project_id, **has_channel}).sort("updated_at", -1).limit(1):
        return doc["discord_channel_id"]
    return None


def claim_ticket_for_work(ticket_id: str, order_id: str, allow_rework: bool) -> dict:
    """Atomically link a work order: status=in_progress, related_order_id, history 'work'.

    Returns {"status", "related_order_id"} as they were BEFORE the update.
    Raises TicketNotFound, TicketDone (resolved/closed, regardless of
    allow_rework) or TicketBusy (in_progress with an order, unless allow_rework).
    """
    oid = _oid(ticket_id)
    now = datetime.now(UTC)
    query: dict = {"_id": oid, "status": {"$nin": _DONE}}
    if not allow_rework:
        query["$or"] = [
            {"status": {"$ne": TicketStatus.IN_PROGRESS.value}},
            {"related_order_id": {"$in": [None, ""]}},
        ]
    prev = db.tickets_col().find_one_and_update(
        query,
        {
            "$set": {"status": TicketStatus.IN_PROGRESS.value, "related_order_id": order_id, "updated_at": now},
            "$push": {
                "history": {
                    "at": now,
                    "kind": "work",
                    "text": f"Work order {order_id}",
                    "status": TicketStatus.IN_PROGRESS.value,
                    "order_id": order_id,
                }
            },
        },
    )
    if prev is None:
        current = get_ticket(ticket_id)  # raises TicketNotFound
        if current.get("status") in _DONE:
            raise TicketDone(ticket_id)
        raise TicketBusy(ticket_id)
    return {"status": prev.get("status"), "related_order_id": prev.get("related_order_id")}


def link_work_order(ticket_id: str, order_id: str, allow_rework: bool) -> str:
    """claim_ticket_for_work, returning only the previous status."""
    return claim_ticket_for_work(ticket_id, order_id, allow_rework)["status"]


def unlink_work_order(
    ticket_id: str,
    previous_status: str,
    previous_order_id: str | None,
    failed_order_id: str = "",
    note: str = "",
) -> None:
    """Undo link_work_order after a failed dispatch: restore status/related_order_id exactly.

    With failed_order_id, only restores while that order is still the linked one
    AND the ticket is still in_progress (a concurrent forced rework or a status
    change made meanwhile wins), removes its 'work' history entry; a
    'work_failed' entry is always recorded.
    """
    oid = _oid(ticket_id)
    now = datetime.now(UTC)
    query: dict = {"_id": oid}
    update: dict = {"$set": {"status": previous_status, "related_order_id": previous_order_id, "updated_at": now}}
    if failed_order_id:
        query["related_order_id"] = failed_order_id
        query["status"] = TicketStatus.IN_PROGRESS.value
        update["$pull"] = {"history": {"kind": "work", "order_id": failed_order_id}}
    db.tickets_col().update_one(query, update)
    if failed_order_id:
        text = f"Work order {failed_order_id} failed to dispatch" + (f": {note}" if note else "")
        db.tickets_col().update_one(
            {"_id": oid},
            {"$push": {"history": {"at": now, "kind": "work_failed", "text": text, "status": None}}},
        )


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


# ---------------------------------------------------------------------------
# Reply drafts. Drafts live in ticket["reply_drafts"] as
# {id, text, status, created_at}. Statuses: pending | rejected | sent, plus a
# transient internal "sending" state: approve claims a pending draft by
# flipping it to "sending" with a conditional update, so concurrent approvals
# cannot both send. It becomes "sent" on success, reverts to "pending" only when
# the send definitely did not happen, and becomes "send_unknown" (terminal, never
# re-armed) when delivery is ambiguous. ("approved" is never persisted; approval is pending -> sending -> sent.)
# ---------------------------------------------------------------------------


class DraftNotFound(Exception):
    """Raised when the draft id does not exist on the ticket."""


class DraftConflict(Exception):
    """Raised when the draft is not in the required (pending) state."""


def add_reply(ticket_id: str, text: str) -> dict:
    """Record a reply that was actually sent (history entry, kind 'reply')."""
    now = datetime.now(UTC)
    res = db.tickets_col().update_one(
        {"_id": _oid(ticket_id)},
        {
            "$set": {"updated_at": now},
            "$push": {"history": {"at": now, "kind": "reply", "text": text, "status": None}},
        },
    )
    if res.matched_count == 0:
        raise TicketNotFound(ticket_id)
    return get_ticket(ticket_id)


def create_draft(ticket_id: str, text: str) -> dict:
    now = datetime.now(UTC)
    draft = {"id": uuid.uuid4().hex, "text": text, "status": "pending", "created_at": now}
    res = db.tickets_col().update_one(
        {"_id": _oid(ticket_id)},
        {"$push": {"reply_drafts": draft}, "$set": {"updated_at": now}},
    )
    if res.matched_count == 0:
        raise TicketNotFound(ticket_id)
    return draft


def _find_draft(ticket_id: str, draft_id: str) -> dict:
    for d in get_ticket(ticket_id).get("reply_drafts") or []:
        if d.get("id") == draft_id:
            return d
    raise DraftNotFound(draft_id)


def _transition(ticket_id: str, draft_id: str, from_status: str, to_status: str, text: str | None = None) -> bool:
    fields = {"reply_drafts.$.status": to_status, "updated_at": datetime.now(UTC)}
    if text is not None:
        fields["reply_drafts.$.text"] = text
    res = db.tickets_col().update_one(
        {"_id": _oid(ticket_id), "reply_drafts": {"$elemMatch": {"id": draft_id, "status": from_status}}},
        {"$set": fields},
    )
    return res.matched_count == 1


def claim_draft(ticket_id: str, draft_id: str, text: str | None = None) -> dict:
    """Atomically move a pending draft to 'sending' (optionally replacing its text).

    Returns the claimed draft. Raises TicketNotFound / DraftNotFound / DraftConflict.
    """
    if not _transition(ticket_id, draft_id, "pending", "sending", text):
        _find_draft(ticket_id, draft_id)  # raises 404-type errors for unknown ticket/draft
        raise DraftConflict(draft_id)
    return _find_draft(ticket_id, draft_id)


def release_draft(ticket_id: str, draft_id: str) -> None:
    """Send failed: put a claimed draft back to pending."""
    _transition(ticket_id, draft_id, "sending", "pending")


def mark_draft_unknown(ticket_id: str, draft_id: str) -> None:
    """Delivery outcome ambiguous: park the claimed draft; it is never auto-retried."""
    _transition(ticket_id, draft_id, "sending", "send_unknown")


def add_reply_unknown(ticket_id: str, text: str) -> None:
    now = datetime.now(UTC)
    db.tickets_col().update_one(
        {"_id": _oid(ticket_id)},
        {"$set": {"updated_at": now}, "$push": {"history": {"at": now, "kind": "reply_unknown", "text": text, "status": None}}},
    )


def finish_draft(ticket_id: str, draft_id: str) -> None:
    """Send succeeded: mark the claimed draft sent and record the reply."""
    _transition(ticket_id, draft_id, "sending", "sent")
    add_reply(ticket_id, _find_draft(ticket_id, draft_id)["text"])


def reject_draft(ticket_id: str, draft_id: str) -> None:
    if not _transition(ticket_id, draft_id, "pending", "rejected"):
        _find_draft(ticket_id, draft_id)
        raise DraftConflict(draft_id)
    now = datetime.now(UTC)
    db.tickets_col().update_one(
        {"_id": _oid(ticket_id)},
        {"$push": {"history": {"at": now, "kind": "draft_rejected", "text": _find_draft(ticket_id, draft_id)["text"], "status": None}}},
    )
