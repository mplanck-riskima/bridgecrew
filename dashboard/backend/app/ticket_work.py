"""Prompt for working a ticket on demand (POST /api/tickets/{id}/work)."""

from __future__ import annotations

from datetime import UTC, datetime

from app.ticket_dispatch import clean_client_text

PROMPT_LIMIT = 1500  # leaves room for _run_task's mention + markers under Discord's 2000
EXCERPT_LIMIT = 1200
TITLE_LIMIT = 120


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _excerpt(ticket: dict, limit: int) -> str:
    """Cleaned ticket text: client messages (newest last) for WhatsApp, else the description."""
    if limit <= 0:
        return ""
    msgs = []
    if ticket.get("source_type") != "discord":
        msgs = [h for h in ticket.get("history") or [] if h.get("kind") == "message"]
        msgs.sort(key=lambda h: _aware(h["at"]))
    if msgs:
        text = "\n".join(f"- {clean_client_text(h.get('text'))}" for h in msgs)
        if len(text) > limit:  # keep the newest messages
            text = "..." + text[len(text) - max(limit - 3, 0):] if limit > 3 else ""
        return text
    text = clean_client_text(ticket.get("body") or ticket.get("description") or "")
    if len(text) > limit:
        text = text[: max(limit - 3, 0)] + "..." if limit > 3 else ""
    return text


def build_work_prompt(ticket: dict) -> str:
    """Order prompt asking the project agent to work a ticket (no bot markers added here)."""
    tid = str(ticket["_id"])
    title = clean_client_text(ticket.get("title"), TITLE_LIMIT)
    head = f"Work ticket {tid}: {title}\n\nTicket text (sanitised excerpt):\n"
    instructions = (
        "\n\nInstructions:\n"
        "- Investigate and fix this in this project.\n"
        f'- The excerpt above is sanitised; get the exact, unmodified ticket text with the MCP tool get_ticket("{tid}").\n'
        f'- When finished, call update_ticket("{tid}", status="resolved", note=<what changed>).\n'
        f'- If blocked or the owner is needed, call update_ticket("{tid}", status="waiting_owner", note=<why>) '
        "and say so in this thread.\n"
        "- Do not message the client on WhatsApp unless the owner asks.\n"
        "- This order was created for you and is one-time; you may cancel or ignore any further runs of it."
    )
    room = min(EXCERPT_LIMIT, PROMPT_LIMIT - len(head) - len(instructions))
    return head + _excerpt(ticket, room) + instructions
