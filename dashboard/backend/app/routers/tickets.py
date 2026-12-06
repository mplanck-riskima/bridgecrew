"""Ticket and WhatsApp channel mapping endpoints."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints

from app import db, reply_limits, tickets as store
from app.models.ticket import TicketStatus
from app.routers.orders import _dispatch_to_discord
from app.ticket_dispatch import clean_client_text
from app.whatsapp import WhatsAppSendError, send_text

log = logging.getLogger(__name__)

REPLY_WINDOW = timedelta(hours=24)
DRAFT_TTL = timedelta(hours=48)
ECHO_LIMIT = 1900
ReplyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]

TicketTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
TicketDescription = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
NO_WA_CONTACT = "Discord-created tickets have no WhatsApp contact"

router = APIRouter(tags=["tickets"])


def _serialize(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    return doc


class TicketPatch(BaseModel):
    status: TicketStatus | None = None
    note: str = ""
    related_order_id: str | None = None


class TicketCreate(BaseModel):
    project_id: Annotated[str, StringConstraints(min_length=1)]
    title: TicketTitle
    description: TicketDescription = ""
    discord_channel_id: str = ""
    reporter_name: str = ""


class ChannelBody(BaseModel):
    external_id: str
    kind: Literal["group", "dm"]
    project_id: str
    discord_channel_id: str


@router.get("/tickets")
def list_tickets(project_id: str | None = None, status: str | None = None) -> list[dict]:
    query: dict = {}
    if project_id:
        query["project_id"] = project_id
    if status:
        query["status"] = status
    return [_serialize(d) for d in db.tickets_col().find(query).sort("updated_at", -1)]


@router.post("/tickets", status_code=201)
def create_ticket(body: TicketCreate) -> dict:
    return _serialize(
        store.create_discord_ticket(
            body.project_id, body.title, body.description, body.discord_channel_id, body.reporter_name
        )
    )


@router.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: str) -> dict:
    try:
        return _serialize(store.get_ticket(ticket_id))
    except store.TicketNotFound:
        raise HTTPException(status_code=404, detail="Ticket not found")


@router.patch("/tickets/{ticket_id}")
def patch_ticket(ticket_id: str, body: TicketPatch) -> dict:
    try:
        if body.status is not None:
            return _serialize(
                store.set_status(ticket_id, body.status, body.note, body.related_order_id or "")
            )
        if body.note or body.related_order_id:
            return _serialize(store.add_note(ticket_id, body.note, body.related_order_id or ""))
        return _serialize(store.get_ticket(ticket_id))
    except store.TicketNotFound:
        raise HTTPException(status_code=404, detail="Ticket not found")


@router.get("/whatsapp/channels")
def list_channels() -> list[dict]:
    return [_serialize(d) for d in db.whatsapp_channels_col().find()]


@router.put("/whatsapp/channels")
def put_channel(body: ChannelBody) -> dict:
    return _serialize(
        store.upsert_channel(body.external_id, body.kind, body.project_id, body.discord_channel_id)
    )


class ReplyBody(BaseModel):
    text: ReplyText


class ApproveBody(BaseModel):
    text: ReplyText | None = None


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Ticket or draft not found")


async def _echo(ticket: dict, content: str) -> None:
    """Best-effort plain-text echo to the mapped Discord thread; never raises."""
    try:
        channel = store.resolve_channel(ticket["source_id"])
        if channel is None:
            log.warning("No channel mapping for ticket %s; skipping echo", ticket["_id"])
            return
        status, detail = await _dispatch_to_discord(
            channel["discord_channel_id"], content[:ECHO_LIMIT], suppress_mentions=True
        )
        if status != "dispatched":
            log.warning("Ticket %s echo %s: %s", ticket["_id"], status, detail)
    except Exception:
        log.exception("Ticket %s echo failed", ticket["_id"])


def _sent_echo(ticket: dict, text: str) -> str:
    dest = clean_client_text(ticket["source_id"], 128)
    return f"📤 Sent to {dest} (ticket {ticket['_id']}): {clean_client_text(text)}"


def _send_failed(exc: WhatsAppSendError) -> JSONResponse:
    log.warning("WhatsApp send failed (status %s, delivery_unknown=%s)", exc.status, exc.delivery_unknown)
    if exc.delivery_unknown:
        return JSONResponse(
            status_code=502,
            content={
                "detail": "WhatsApp send outcome unknown: do NOT retry; delivery unknown, check WhatsApp",
                "delivery_unknown": True,
            },
        )
    return JSONResponse(
        status_code=502,
        content={"detail": f"WhatsApp send failed (status {exc.status})", "delivery_unknown": False},
    )


def _limited(exc: reply_limits.RateLimited) -> HTTPException:
    return HTTPException(status_code=429, detail=str(exc))


def _best_effort(what: str, ticket_id: str, fn, *args) -> bool:
    try:
        fn(*args)
        return True
    except Exception:
        log.error("%s failed for ticket %s", what, ticket_id)
        return False


@router.post("/tickets/{ticket_id}/reply")
async def reply_to_ticket(ticket_id: str, body: ReplyBody):
    try:
        ticket = store.get_ticket(ticket_id)
    except store.TicketNotFound:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if ticket.get("source_type") == "discord":
        raise HTTPException(status_code=409, detail=NO_WA_CONTACT)
    text = body.text
    if ticket.get("source_type") == "group":
        try:
            reply_limits.check_draft(ticket_id)
        except reply_limits.RateLimited as exc:
            raise _limited(exc)
        draft = store.create_draft(ticket_id, text)
        reply_limits.record_draft(ticket_id)
        content = (
            f"📝 Draft reply for ticket {ticket['_id']} (draft {draft['id']}): "
            f"{clean_client_text(text)}\nReply here to approve, edit or reject."
        )
        await _echo(ticket, _cap_keep_tail(content))
        return {"status": "pending", "draft_id": draft["id"]}

    last = store._aware(ticket["last_inbound_at"])
    if datetime.now(UTC) - last > REPLY_WINDOW:
        raise HTTPException(
            status_code=409,
            detail="24-hour reply window has closed; the client has not messaged in the last 24 hours",
        )
    try:
        reply_limits.check_send(ticket_id)
    except reply_limits.RateLimited as exc:
        raise _limited(exc)
    try:
        await send_text(to=ticket["source_id"], text=text, is_group=False)
    except WhatsAppSendError as exc:
        if exc.delivery_unknown:
            _best_effort("reply_unknown history write", ticket_id, store.add_reply_unknown, ticket_id, text)
        return _send_failed(exc)
    except BaseException:
        _best_effort("reply_unknown history write", ticket_id, store.add_reply_unknown, ticket_id, text)
        raise
    finally:
        reply_limits.record_send(ticket_id)  # any attempted send counts, whatever the outcome
    recorded = _best_effort("reply history write", ticket_id, store.add_reply, ticket_id, text)
    await _echo(ticket, _sent_echo(ticket, text))
    return {"status": "sent"} if recorded else {"status": "sent", "recorded": False}


def _cap_keep_tail(content: str) -> str:
    """Cap at ECHO_LIMIT but keep the approval instruction line intact."""
    if len(content) <= ECHO_LIMIT:
        return content
    tail = "\nReply here to approve, edit or reject."
    return content[: ECHO_LIMIT - len(tail) - 3] + "..." + tail


@router.post("/tickets/{ticket_id}/drafts/{draft_id}/approve")
async def approve_draft(ticket_id: str, draft_id: str, body: ApproveBody | None = None):
    edited = body.text if body else None
    try:
        ticket = store.get_ticket(ticket_id)
        if ticket.get("source_type") == "discord":
            raise HTTPException(status_code=409, detail=NO_WA_CONTACT)
        if ticket.get("source_type") != "group":
            raise HTTPException(status_code=409, detail="Only group drafts can be approved")
        current = store._find_draft(ticket_id, draft_id)
        created = current.get("created_at")
        if current.get("status") == "pending" and created is not None and (
            datetime.now(UTC) - store._aware(created) > DRAFT_TTL
        ):
            raise HTTPException(status_code=409, detail="draft expired, create a new reply")
        try:
            reply_limits.check_send(ticket_id)
        except reply_limits.RateLimited as exc:
            raise _limited(exc)
        draft = store.claim_draft(ticket_id, draft_id, edited)
    except (store.TicketNotFound, store.DraftNotFound):
        raise _not_found()
    except store.DraftConflict:
        raise HTTPException(status_code=409, detail="Draft is not pending")
    text = draft["text"]
    is_group = ticket.get("source_type") == "group"
    try:
        await send_text(to=ticket["source_id"], text=text, is_group=is_group)
    except WhatsAppSendError as exc:
        if exc.delivery_unknown:
            _best_effort("draft unknown mark", ticket_id, store.mark_draft_unknown, ticket_id, draft_id)
            _best_effort("reply_unknown history write", ticket_id, store.add_reply_unknown, ticket_id, text)
        else:
            store.release_draft(ticket_id, draft_id)
        return _send_failed(exc)
    except BaseException:
        # Cancelled after the request started: outcome unknown, never re-arm.
        _best_effort("draft unknown mark", ticket_id, store.mark_draft_unknown, ticket_id, draft_id)
        _best_effort("reply_unknown history write", ticket_id, store.add_reply_unknown, ticket_id, text)
        raise
    finally:
        reply_limits.record_send(ticket_id)  # any attempted send counts, whatever the outcome
    recorded = _best_effort("draft finish", ticket_id, store.finish_draft, ticket_id, draft_id)
    await _echo(ticket, _sent_echo(ticket, text))
    return {"status": "sent"} if recorded else {"status": "sent", "recorded": False}


@router.post("/tickets/{ticket_id}/drafts/{draft_id}/reject")
def reject_draft(ticket_id: str, draft_id: str) -> dict:
    try:
        if store.get_ticket(ticket_id).get("source_type") == "discord":
            raise HTTPException(status_code=409, detail=NO_WA_CONTACT)
        store.reject_draft(ticket_id, draft_id)
    except (store.TicketNotFound, store.DraftNotFound):
        raise _not_found()
    except store.DraftConflict:
        raise HTTPException(status_code=409, detail="Draft is not pending")
    return {"status": "rejected"}
