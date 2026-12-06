"""Ticket and WhatsApp channel mapping endpoints."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints

from app import db, reply_limits, scheduler as sched, tickets as store
from app.models.ticket import NO_WHATSAPP_SOURCES, TicketStatus
from app.order_time import iso_z, parse_run_at
from app.routers import orders as orders_router
from app.routers.orders import _dispatch_to_discord
from app.ticket_dispatch import clean_client_text
from app.ticket_work import build_work_prompt, supersede_work_order
from app.whatsapp import WhatsAppSendError, send_text

log = logging.getLogger(__name__)

REPLY_WINDOW = timedelta(hours=24)
DRAFT_TTL = timedelta(hours=48)
ECHO_LIMIT = 1900
ReplyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]

TicketTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
TicketDescription = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
# Goes into an "[order-feature:...]" marker, so no brackets or newlines.
FeatureName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100, pattern=r"^[^\[\]\r\n]*$")]
NO_WA_CONTACT = "Discord-created tickets have no WhatsApp contact"

router = APIRouter(tags=["tickets"])


def _utc_strings(value):
    """Recursively render datetimes as ...Z strings (Mongo returns naive UTC)."""
    if isinstance(value, datetime):
        return iso_z(value)
    if isinstance(value, dict):
        return {k: _utc_strings(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_utc_strings(v) for v in value]
    return value


def _serialize(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    return _utc_strings(doc)


class TicketPatch(BaseModel):
    status: TicketStatus | None = None
    note: str = ""
    related_order_id: str | None = None
    feature_name: FeatureName | None = None


class TicketCreate(BaseModel):
    project_id: Annotated[str, StringConstraints(min_length=1)]
    title: TicketTitle
    description: TicketDescription = ""
    discord_channel_id: str = ""
    reporter_name: str = ""
    feature_name: FeatureName = ""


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
            body.project_id, body.title, body.description, body.discord_channel_id, body.reporter_name,
            body.feature_name,
        )
    )


@router.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: str) -> dict:
    try:
        return _serialize(store.get_ticket(ticket_id))
    except store.TicketNotFound:
        raise HTTPException(status_code=404, detail="Ticket not found")


def _supersede_quietly(order_id: str, ticket_id: str) -> None:
    """Disable a replaced/obsolete pending work order; never raises into the caller."""
    try:
        if supersede_work_order(order_id, ticket_id):
            log.info("Ticket %s: superseded pending work order %s", ticket_id, order_id)
    except Exception:
        log.exception("Ticket %s: could not supersede work order %s", ticket_id, order_id)


@router.patch("/tickets/{ticket_id}")
def patch_ticket(ticket_id: str, body: TicketPatch) -> dict:
    try:
        if body.feature_name is not None:
            store.set_feature(ticket_id, body.feature_name)
        if body.status is not None:
            doc = store.set_status(ticket_id, body.status, body.note, body.related_order_id or "")
            if doc.get("status") in _CANCELS_WORK_STATUSES and doc.get("related_order_id"):
                _supersede_quietly(str(doc["related_order_id"]), ticket_id)
            return _serialize(doc)
        if body.note or body.related_order_id:
            return _serialize(store.add_note(ticket_id, body.note, body.related_order_id or ""))
        return _serialize(store.get_ticket(ticket_id))
    except store.TicketNotFound:
        raise HTTPException(status_code=404, detail="Ticket not found")


class WorkBody(BaseModel):
    run_at: str = ""
    force: bool = False
    discord_channel_id: str = ""


_DONE_STATUSES = (TicketStatus.RESOLVED.value, TicketStatus.CLOSED.value)
# PATCHing to one of these cancels a not-yet-run work order (done, or parked).
_CANCELS_WORK_STATUSES = _DONE_STATUSES + (TicketStatus.BACKLOG.value, TicketStatus.WAITING_OWNER.value)
BUSY_DETAIL = "Ticket is already being worked (in_progress with an order); pass force=true to re-run"
DONE_DETAIL = "Ticket is resolved/closed; reopen it before working it"


@router.post("/tickets/{ticket_id}/work")
async def work_ticket(ticket_id: str, body: WorkBody | None = None) -> dict:
    """Work a ticket now (or at run_at) via a one-time order to the project's Discord thread.

    The ticket is linked (in_progress + related_order_id) BEFORE dispatch so a fast
    agent's update_ticket(resolved) can't be overwritten; a failed immediate
    dispatch restores the previous status/related_order_id and deletes the order.
    """
    body = body or WorkBody()
    try:
        ticket = store.get_ticket(ticket_id)
    except store.TicketNotFound:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if ticket.get("status") in _DONE_STATUSES:
        raise HTTPException(status_code=409, detail=DONE_DETAIL)
    if not body.force and ticket.get("status") == TicketStatus.IN_PROGRESS.value and ticket.get("related_order_id"):
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)

    now = datetime.now(UTC)
    run_at = None
    if body.run_at.strip():
        try:
            run_at = parse_run_at(body.run_at)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if run_at < now - timedelta(seconds=60):
            raise HTTPException(status_code=422, detail="run_at is in the past")
    immediate = run_at is None or run_at <= now
    run_at = run_at or now

    channel_id = store.resolve_work_channel(ticket, body.discord_channel_id)
    if not channel_id:
        raise HTTPException(
            status_code=422, detail="No Discord channel for this ticket's project: pass discord_channel_id"
        )

    title = str(ticket.get("title") or "")
    order = {
        "name": f"Work ticket: {title[:60]}",
        "project_id": ticket.get("project_id", ""),
        "discord_channel_id": channel_id,
        "prompt": build_work_prompt(ticket),
        "prompt_template_id": "",
        "cron_expr": "",
        "run_at": run_at,
        "completed_at": None,
        "enabled": True,
        "feature_name": ticket.get("feature_name", ""),
        "last_run": None,
        "last_status": "unknown",
        "ticket_id": ticket_id,
    }
    order["_id"] = db.orders_col().insert_one(order).inserted_id
    order_id = str(order["_id"])

    # Until the link succeeds the order must not survive: any failure deletes it
    # (an orphaned enabled order would fire on the next reload_schedules()).
    try:
        prev = store.claim_ticket_for_work(ticket_id, order_id, allow_rework=body.force)
    except BaseException as exc:
        db.orders_col().delete_one({"_id": order["_id"]})
        if isinstance(exc, store.TicketNotFound):
            raise HTTPException(status_code=404, detail="Ticket not found")
        if isinstance(exc, (store.TicketBusy, store.TicketDone)):
            raise HTTPException(
                status_code=409, detail=DONE_DETAIL if isinstance(exc, store.TicketDone) else BUSY_DETAIL
            )
        raise

    scheduled_for = None
    if immediate:
        try:
            status, detail = await orders_router._run_task(order)
        except Exception as exc:
            log.exception("Ticket %s work dispatch raised", ticket_id)
            status, detail = "failed", f"dispatch error: {exc}"
        if status != "dispatched":
            store.unlink_work_order(
                ticket_id, prev["status"], prev["related_order_id"], failed_order_id=order_id, note=f"{status}: {detail}"
            )
            db.orders_col().delete_one({"_id": order["_id"]})
            raise HTTPException(status_code=502, detail=f"Work order dispatch {status}: {detail}")
    else:
        sched.reload_schedules()
        scheduled_for = iso_z(run_at)

    previous_order_id = prev.get("related_order_id")
    if previous_order_id and str(previous_order_id) != order_id:
        _supersede_quietly(str(previous_order_id), ticket_id)

    return {"order_id": order_id, "scheduled_for": scheduled_for, "ticket": _serialize(store.get_ticket(ticket_id))}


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
    if ticket.get("source_type") in NO_WHATSAPP_SOURCES:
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
        if ticket.get("source_type") in NO_WHATSAPP_SOURCES:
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
        if store.get_ticket(ticket_id).get("source_type") in NO_WHATSAPP_SOURCES:
            raise HTTPException(status_code=409, detail=NO_WA_CONTACT)
        store.reject_draft(ticket_id, draft_id)
    except (store.TicketNotFound, store.DraftNotFound):
        raise _not_found()
    except store.DraftConflict:
        raise HTTPException(status_code=409, detail="Draft is not pending")
    return {"status": "rejected"}
