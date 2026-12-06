"""Public WhatsApp Cloud API webhook (signature-verified, not behind _auth)."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pymongo.errors import DuplicateKeyError

from app import db, tickets
from app.config import settings
from app.routers.orders import _dispatch_to_discord
from app.ticket_dispatch import clean_client_text, schedule_dispatch
from app.whatsapp import verify_signature

log = logging.getLogger(__name__)
router = APIRouter()

CLAIM_TTL = timedelta(seconds=60)
MEDIA_TYPES = ("image", "document", "video", "audio")  # become tickets via a text note

_notice_tasks: set[asyncio.Task] = set()  # strong refs so background notices aren't GC'd


@dataclass
class InboundMessage:
    wa_message_id: str
    external_id: str
    kind: str  # "dm" | "group"
    sender_phone: str
    sender_name: str
    text: str | None
    timestamp: datetime
    msg_type: str = "text"


def _ts(raw) -> datetime:
    try:
        return datetime.fromtimestamp(int(raw), UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(UTC)


def parse_events(payload: dict) -> list[InboundMessage]:
    """Flatten a Meta webhook payload into inbound messages.

    Assumption: group messages carry the group id in the message's `group_id`
    field (Meta Groups API webhook); DMs have no such field.
    """
    out: list[InboundMessage] = []
    if not isinstance(payload, dict):
        return out
    for entry in payload.get("entry") or []:
        for change in (entry or {}).get("changes") or []:
            value = (change or {}).get("value") or {}
            names = {
                c.get("wa_id"): (c.get("profile") or {}).get("name", "")
                for c in value.get("contacts") or []
                if isinstance(c, dict)
            }
            for m in value.get("messages") or []:
                if not isinstance(m, dict) or not m.get("id") or not m.get("from"):
                    continue
                mtype = m.get("type") or ""
                text = None
                if mtype == "text":
                    text = (m.get("text") or {}).get("body")
                elif mtype in MEDIA_TYPES:
                    media = m.get(mtype) if isinstance(m.get(mtype), dict) else {}
                    caption = str(media.get("caption") or "").strip()
                    text = f"[attachment: {mtype}]" + (f" {caption}" if caption else "")
                group_id = m.get("group_id")
                out.append(
                    InboundMessage(
                        wa_message_id=m["id"],
                        external_id=group_id or m["from"],
                        kind="group" if group_id else "dm",
                        sender_phone=m["from"],
                        sender_name=names.get(m["from"], ""),
                        text=text,
                        timestamp=_ts(m.get("timestamp")),
                        msg_type=mtype,
                    )
                )
    return out


@router.get("/whatsapp/webhook")
async def verify_webhook(
    mode: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge"),
) -> PlainTextResponse:
    expected = settings.WHATSAPP_VERIFY_TOKEN
    if mode == "subscribe" and expected and hmac.compare_digest(token.encode(), expected.encode()):
        return PlainTextResponse(challenge)
    raise HTTPException(status_code=403, detail="Verification failed")


async def _notify_unmapped(channel: str, msg: InboundMessage) -> None:
    text = (
        f"unmapped WhatsApp sender: {clean_client_text(msg.external_id, 128)} ({msg.kind}) "
        f"{clean_client_text(msg.sender_name, 64)}"
    ).rstrip()
    try:
        await _dispatch_to_discord(channel, text, suppress_mentions=True)
    except Exception:
        log.exception("Failed to post unmapped-sender notice")


def _announce_unmapped(msg: InboundMessage) -> None:
    """Post the unmapped-sender notice once per external_id, in the background."""
    channel = settings.DISCORD_CHANNEL_ID
    if not channel:
        return
    try:
        db.whatsapp_unmapped_col().insert_one(
            {"external_id": msg.external_id, "kind": msg.kind, "first_seen_at": datetime.now(UTC)}
        )
    except DuplicateKeyError:
        return  # already announced
    except Exception:
        log.exception("Failed to record unmapped sender %s", msg.external_id)
        return
    task = asyncio.get_running_loop().create_task(_notify_unmapped(channel, msg))
    _notice_tasks.add(task)
    task.add_done_callback(_notice_tasks.discard)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _claim(msg: InboundMessage) -> bool:
    """Atomically claim a message for processing; False if it must be skipped.

    Skip when already processed, or when another delivery claimed it within
    CLAIM_TTL (in flight). A stale unprocessed claim (earlier attempt failed)
    is re-claimed and reprocessed.
    """
    col = db.whatsapp_messages_col()
    now = datetime.now(UTC)
    try:
        col.insert_one(
            {
                "wa_message_id": msg.wa_message_id,
                "external_id": msg.external_id,
                "kind": msg.kind,
                "type": msg.msg_type,
                "sender_phone": msg.sender_phone,
                "received_at": msg.timestamp,
                "stored_at": now,
                "claimed_at": now,
                "processed": False,
            }
        )
        return True
    except DuplicateKeyError:
        pass
    existing = col.find_one({"wa_message_id": msg.wa_message_id})
    if existing is None or existing.get("processed") is True:
        return False
    claimed_at = existing.get("claimed_at")
    if claimed_at is not None and _aware(claimed_at) > now - CLAIM_TTL:
        return False
    flt = {"_id": existing["_id"], "processed": existing.get("processed", False)}
    flt["claimed_at"] = claimed_at
    return col.find_one_and_update(flt, {"$set": {"claimed_at": now}}) is not None


async def _handle(msg: InboundMessage) -> None:
    if not _claim(msg):
        return
    # On failure the row stays processed=False; release the claim so Meta's
    # immediate retry reprocesses (the CLAIM_TTL remains the fallback).
    try:
        ticket_id = await _route(msg)
    except Exception:
        try:
            db.whatsapp_messages_col().update_one(
                {"wa_message_id": msg.wa_message_id, "processed": False},
                {"$set": {"claimed_at": datetime(1970, 1, 1, tzinfo=UTC)}},
            )
        except Exception:
            log.exception("Failed to release claim for WhatsApp message %s", msg.wa_message_id)
        raise
    try:
        db.whatsapp_messages_col().update_one(
            {"wa_message_id": msg.wa_message_id}, {"$set": {"processed": True}}
        )
    except Exception:
        # Ticket exists; a redelivery after CLAIM_TTL would reprocess it (accepted).
        log.exception("Failed to mark WhatsApp message %s processed", msg.wa_message_id)
    if ticket_id:
        try:
            schedule_dispatch(ticket_id)
        except Exception:
            log.exception("schedule_dispatch failed for ticket %s", ticket_id)


async def _route(msg: InboundMessage) -> str | None:
    """Create/append the ticket for a message; returns its id, or None if no ticket."""
    text = (msg.text or "").strip()
    if (msg.msg_type != "text" and msg.msg_type not in MEDIA_TYPES) or not any(c.isalnum() for c in text):
        return None

    channel = tickets.resolve_channel(msg.external_id)
    if channel is None:
        _announce_unmapped(msg)
        return None

    project_id = channel["project_id"]
    open_ticket = tickets.find_open_ticket(project_id, msg.external_id, msg.sender_phone, msg.timestamp)
    if open_ticket is not None:
        ticket_id = str(open_ticket["_id"])
        tickets.append_message(ticket_id, text, msg.wa_message_id, msg.timestamp)
    else:
        doc = tickets.create_ticket(
            project_id=project_id,
            title=text[:80],
            body=text,
            reporter_phone=msg.sender_phone,
            reporter_name=msg.sender_name,
            source_type=msg.kind,
            source_id=msg.external_id,
            wa_message_id=msg.wa_message_id,
            at=msg.timestamp,
        )
        ticket_id = str(doc["_id"])
    return ticket_id


@router.post("/whatsapp/webhook")
async def receive_webhook(request: Request):
    if not settings.WHATSAPP_APP_SECRET:
        raise HTTPException(status_code=503, detail="WhatsApp webhook not configured")
    raw = await request.body()
    if not verify_signature(raw, request.headers.get("x-hub-signature-256")):
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        payload = json.loads(raw)
    except ValueError:
        return {"status": "ok"}
    failed = False
    for msg in parse_events(payload):
        try:
            await _handle(msg)
        except Exception:
            failed = True
            log.exception("Failed handling WhatsApp message %s", msg.wa_message_id)
    if failed:
        # Non-2xx so Meta redelivers; successful messages dedupe on retry.
        return JSONResponse({"status": "error"}, status_code=500)
    return {"status": "ok"}
