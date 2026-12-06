"""Debounced triage dispatch of WhatsApp tickets to the project's Discord thread."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from app import tickets
from app.models.ticket import NO_WHATSAPP_SOURCES, TicketStatus
from app.routers.orders import _dispatch_to_discord, _get_bot_id

log = logging.getLogger(__name__)

DEBOUNCE_SECONDS = 180
DISCORD_LIMIT = 2000
RETRY_DELAYS = (60, 120, 240)  # backoff after a failed dispatch; len() = max retries

_pending: dict[str, asyncio.Task] = {}
_attempts: dict[str, int] = {}  # failed attempts so far, per ticket (in memory)


def clean_client_text(text, limit: int | None = None) -> str:
    """Neutralise client-controlled text: brackets (bot markers) and Discord mentions."""
    t = str(text or "")
    if limit is not None:
        t = t[:limit]
    t = t.replace("[", "［").replace("]", "］")  # fullwidth brackets
    return t.replace("@", "@\u200b")  # zero-width space; also defuses <@id> / <@&id> / @everyone


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def new_messages(ticket: dict) -> list[dict]:
    """Client messages newer than the last dispatch (all of them on first dispatch), oldest first."""
    last = ticket.get("last_dispatched_at")
    msgs = [h for h in ticket.get("history") or [] if h.get("kind") == "message"]
    if last is not None:
        msgs = [h for h in msgs if _aware(h["at"]) > _aware(last)]
    return sorted(msgs, key=lambda h: _aware(h["at"]))


def _first_dispatch(ticket: dict) -> bool:
    return ticket.get("status") == TicketStatus.NEW.value and ticket.get("last_dispatched_at") is None


FEATURE_HINT = "- This ticket has no feature. If one clearly applies, set it with update_ticket(feature_name=...)."


def build_prompt(ticket: dict, bot_id: str) -> str:
    tid = str(ticket["_id"])
    reporter = ticket.get("reporter") or {}
    mention = f"<@{bot_id}> " if bot_id else ""
    project_id = ticket.get("project_id", "")
    if _first_dispatch(ticket):
        what = f"New client ticket {tid}"
    else:
        what = f"Follow-up on ticket {tid} (status {clean_client_text(ticket.get('status'), 32)})"
    head = (
        f"{mention}{what} from {clean_client_text(reporter.get('name'), 64) or 'unknown'} "
        f"({clean_client_text(reporter.get('phone'), 64) or 'unknown'}) via WhatsApp {ticket.get('source_type', 'dm')}.\n"
        f"Ticket title: {' '.join(clean_client_text(ticket.get('title'), 80).split())}\n\n"
        "Messages (oldest first):\n"
    )
    hint = "" if ticket.get("feature_name") else f"\n{FEATURE_HINT}"
    tail = (
        "\n\nChoose one:\n"
        "1. Fix it in place now.\n"
        "2. Create a follow-up order with `create_order` for later work.\n"
        '3. Hold: call `update_ticket(status="waiting_owner")` and say so in this thread.\n'
        "Record the outcome with `update_ticket`. Replies to DMs are sent immediately; "
        "replies to groups become drafts that need owner approval. "
        "Never invent fixes or promise timelines you can't keep."
        f"{hint}"
        f"\n\n[order]\n[scheduled-project:{project_id}]"
    )
    msgs = new_messages(ticket)
    if msgs:
        body = "\n".join(
            f"- {_aware(h['at']).strftime('%Y-%m-%d %H:%M UTC')}: {clean_client_text(h.get('text'))}" for h in msgs
        )
    else:  # nothing new (e.g. legacy ticket without history): show the original text
        body = clean_client_text(ticket.get("body"))
    room = DISCORD_LIMIT - len(tail)
    if len(head) > room:
        return head[: max(room - 3, 0)] + "..." + tail
    body_room = room - len(head)
    if len(body) > body_room:  # truncate from the FRONT so the newest messages survive
        body = "..." + body[len(body) - max(body_room - 3, 0):] if body_room > 3 else ""
    return head + body + tail


def _never_dispatched(ticket: dict) -> bool:
    return ticket.get("source_type") in NO_WHATSAPP_SOURCES or ticket.get("status") == TicketStatus.BACKLOG.value


async def dispatch_now(ticket_id: str) -> str:
    ticket = tickets.get_ticket(ticket_id)
    if _never_dispatched(ticket):
        return "skipped"
    if ticket.get("status") in (TicketStatus.CLOSED.value, TicketStatus.RESOLVED.value):
        return "skipped"
    channel = tickets.resolve_channel(ticket["source_id"])
    if channel is None:
        log.warning("No channel mapping for ticket %s (%s)", ticket_id, ticket.get("source_id"))
        return "skipped"
    bot_id = await _get_bot_id()
    if not bot_id:
        # Without the mention the bot would ignore the prompt: treat as failed (retried).
        log.warning("Ticket %s dispatch failed: bot id unavailable", ticket_id)
        return "failed"
    msgs = new_messages(ticket)
    watermark = max((_aware(h["at"]) for h in msgs), default=_aware(ticket["last_inbound_at"]))
    status, detail = await _dispatch_to_discord(channel["discord_channel_id"], build_prompt(ticket, bot_id))
    if status == "dispatched":
        tickets.mark_dispatched(ticket_id, watermark)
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
        try:
            status = await dispatch_now(ticket_id)
        except Exception:
            log.exception("Ticket dispatch failed for %s", ticket_id)
            status = "failed"
        if status == "failed":
            _retry(ticket_id)
        else:
            _attempts.pop(ticket_id, None)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Ticket dispatch failed for %s", ticket_id)


def _retry(ticket_id: str) -> None:
    n = _attempts.get(ticket_id, 0)
    if n >= len(RETRY_DELAYS):
        _attempts.pop(ticket_id, None)
        log.error("Ticket %s dispatch failed %d times; giving up until the next message or restart", ticket_id, n + 1)
        return
    _attempts[ticket_id] = n + 1
    log.warning("Ticket %s dispatch retry %d in %ss", ticket_id, n + 1, RETRY_DELAYS[n])
    _schedule(ticket_id, RETRY_DELAYS[n])


def _schedule(ticket_id: str, delay: float) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.warning("schedule_dispatch(%s): no running event loop; not dispatching", ticket_id)
        return
    old = _pending.pop(ticket_id, None)
    if old is not None and old is not asyncio.current_task():
        old.cancel()
    _pending[ticket_id] = loop.create_task(_run_after_debounce(ticket_id, delay))


def schedule_dispatch(ticket_id: str) -> None:
    """(Re)start the debounce for a ticket; a fresh trigger resets its retry budget."""
    try:
        if _never_dispatched(tickets.get_ticket(ticket_id)):
            return
    except tickets.TicketNotFound:
        pass
    except Exception as exc:
        # Fail open: dispatch_now re-checks the ticket before posting anything.
        log.warning("schedule_dispatch(%s): ticket lookup failed (%s); scheduling anyway", ticket_id, exc)
    _attempts.pop(ticket_id, None)
    _schedule(ticket_id, DEBOUNCE_SECONDS)


async def recover_pending_dispatches() -> int:
    """Startup recovery: schedule dispatch for tickets a restart may have dropped.

    Never raises (Mongo may be down at boot); returns the number scheduled.
    """
    try:
        pending = await asyncio.to_thread(tickets.tickets_needing_dispatch)
    except Exception:
        log.exception("Ticket dispatch recovery: could not query tickets")
        return 0
    for doc in pending:
        try:
            schedule_dispatch(str(doc["_id"]))
        except Exception:
            log.exception("Ticket dispatch recovery failed for %s", doc.get("_id"))
    if pending:
        log.info("Ticket dispatch recovery: scheduled %d ticket(s)", len(pending))
    return len(pending)
