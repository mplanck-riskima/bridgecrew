"""Public WhatsApp Cloud API webhook (signature-verified, not behind _auth)."""

from __future__ import annotations

import hmac
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pymongo.errors import DuplicateKeyError

from app import db, tickets
from app.config import settings
from app.routers.orders import _dispatch_to_discord
from app.ticket_dispatch import schedule_dispatch
from app.whatsapp import verify_signature

log = logging.getLogger(__name__)
router = APIRouter()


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


async def _notify_unmapped(msg: InboundMessage) -> None:
    channel = settings.DISCORD_CHANNEL_ID
    if not channel:
        return
    text = f"unmapped WhatsApp sender: {msg.external_id} ({msg.kind}) {msg.sender_name}".rstrip()
    try:
        await _dispatch_to_discord(channel, text)
    except Exception:
        log.exception("Failed to post unmapped-sender notice")


async def _handle(msg: InboundMessage) -> None:
    try:
        db.whatsapp_messages_col().insert_one(
            {
                "wa_message_id": msg.wa_message_id,
                "external_id": msg.external_id,
                "kind": msg.kind,
                "type": msg.msg_type,
                "sender_phone": msg.sender_phone,
                "received_at": msg.timestamp,
                "stored_at": datetime.now(UTC),
            }
        )
    except DuplicateKeyError:
        return

    text = (msg.text or "").strip()
    if msg.msg_type != "text" or not any(c.isalnum() for c in text):
        return

    channel = tickets.resolve_channel(msg.external_id)
    if channel is None:
        await _notify_unmapped(msg)
        return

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
    schedule_dispatch(ticket_id)


@router.post("/whatsapp/webhook")
async def receive_webhook(request: Request) -> dict:
    if not settings.WHATSAPP_APP_SECRET:
        raise HTTPException(status_code=503, detail="WhatsApp webhook not configured")
    raw = await request.body()
    if not verify_signature(raw, request.headers.get("x-hub-signature-256")):
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        payload = json.loads(raw)
    except ValueError:
        return {"status": "ok"}
    for msg in parse_events(payload):
        try:
            await _handle(msg)
        except Exception:
            log.exception("Failed handling WhatsApp message %s", msg.wa_message_id)
    return {"status": "ok"}
