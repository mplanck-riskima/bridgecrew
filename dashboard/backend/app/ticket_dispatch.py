"""Debounced triage dispatch of WhatsApp tickets to the project's Discord thread."""

from __future__ import annotations

import asyncio
import logging

from app import tickets
from app.models.ticket import TicketStatus
from app.routers.orders import _dispatch_to_discord, _get_bot_id

log = logging.getLogger(__name__)

DEBOUNCE_SECONDS = 180
DISCORD_LIMIT = 2000

_pending: dict[str, asyncio.Task] = {}


def clean_client_text(text, limit: int | None = None) -> str:
    """Neutralise client-controlled text: brackets (bot markers) and Discord mentions."""
    t = str(text or "")
    if limit is not None:
        t = t[:limit]
    t = t.replace("[", "［").replace("]", "］")  # fullwidth brackets
    return t.replace("@", "@​")  # also defuses <@id> / <@&id> / @everyone


def build_prompt(ticket: dict, bot_id: str) -> str:
    tid = str(ticket["_id"])
    reporter = ticket.get("reporter") or {}
    mention = f"<@{bot_id}> " if bot_id else ""
    project_id = ticket.get("project_id", "")
    head = (
        f"{mention}New client ticket {tid} from {clean_client_text(reporter.get('name'), 64) or 'unknown'} "
        f"({clean_client_text(reporter.get('phone'), 64) or 'unknown'}) via WhatsApp {ticket.get('source_type', 'dm')}.\n\n"
        "Message:\n"
    )
    tail = (
        "\n\nChoose one:\n"
        "1. Fix it in place now.\n"
        "2. Create a follow-up order with `create_order` for later work.\n"
        '3. Hold: call `update_ticket(status="waiting_owner")` and say so in this thread.\n'
        "Record the outcome with `update_ticket`. Replies to DMs are sent immediately; "
        "replies to groups become drafts that need owner approval. "
        "Never invent fixes or promise timelines you can't keep."
        f"\n\n[order]\n[scheduled-project:{project_id}]"
    )
    core = head + clean_client_text(ticket.get("body"))
    room = DISCORD_LIMIT - len(tail)
    if len(core) > room:
        core = core[: max(room - 3, 0)] + "..."
    return core + tail


async def dispatch_now(ticket_id: str) -> str:
    ticket = tickets.get_ticket(ticket_id)
    if ticket.get("status") in (TicketStatus.CLOSED.value, TicketStatus.RESOLVED.value):
        return "skipped"
    channel = tickets.resolve_channel(ticket["source_id"])
    if channel is None:
        log.warning("No channel mapping for ticket %s (%s)", ticket_id, ticket.get("source_id"))
        return "skipped"
    bot_id = await _get_bot_id()
    status, detail = await _dispatch_to_discord(channel["discord_channel_id"], build_prompt(ticket, bot_id))
    if status == "dispatched":
        if tickets.get_ticket(ticket_id).get("status") == TicketStatus.NEW.value:
            tickets.set_status(ticket_id, TicketStatus.TRIAGED, note="Dispatched to project thread")
    else:
        log.warning("Ticket %s dispatch %s: %s", ticket_id, status, detail)
    return status


async def _run_after_debounce(ticket_id: str, delay: float) -> None:
    try:
        await asyncio.sleep(delay)
        if _pending.get(ticket_id) is asyncio.current_task():
            del _pending[ticket_id]
        await dispatch_now(ticket_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Ticket dispatch failed for %s", ticket_id)


def schedule_dispatch(ticket_id: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.warning("schedule_dispatch(%s): no running event loop; not dispatching", ticket_id)
        return
    old = _pending.pop(ticket_id, None)
    if old is not None:
        old.cancel()
    _pending[ticket_id] = loop.create_task(_run_after_debounce(ticket_id, DEBOUNCE_SECONDS))
