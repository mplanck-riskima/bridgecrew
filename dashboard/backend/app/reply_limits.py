"""In-memory sliding-window rate limits for outbound WhatsApp replies.

Single dashboard instance assumed: windows live in process memory and reset on
restart. Check BEFORE sending; record only once a send was attempted (any
outcome, including delivery-unknown). Draft rejection is never limited.
"""

from __future__ import annotations

import time
from collections import deque

TICKET_SENDS = (5, 600)  # per ticket: 5 sends per 10 minutes (DM replies + draft approvals)
GLOBAL_SENDS = (30, 60)  # all tickets: 30 sends per minute
TICKET_DRAFTS = (10, 600)  # per ticket: 10 group-draft creations per 10 minutes

_windows: dict[tuple, deque] = {}


class RateLimited(Exception):
    """Raised by check_* when a limit is reached; str(exc) is the HTTP detail."""


def _now() -> float:
    return time.monotonic()


def _hits(key: tuple, window: float) -> deque:
    q = _windows.setdefault(key, deque())
    cutoff = _now() - window
    while q and q[0] <= cutoff:
        q.popleft()
    return q


def _check(key: tuple, limit: tuple[int, float], what: str) -> None:
    count, window = limit
    if len(_hits(key, window)) >= count:
        raise RateLimited(f"Rate limit reached: {what} ({count} per {int(window)}s); try again later")


def check_send(ticket_id: str) -> None:
    _check(("send", str(ticket_id)), TICKET_SENDS, "replies for this ticket")
    _check(("send",), GLOBAL_SENDS, "replies across all tickets")


def record_send(ticket_id: str) -> None:
    now = _now()
    _windows.setdefault(("send", str(ticket_id)), deque()).append(now)
    _windows.setdefault(("send",), deque()).append(now)


def check_draft(ticket_id: str) -> None:
    _check(("draft", str(ticket_id)), TICKET_DRAFTS, "reply drafts for this ticket")


def record_draft(ticket_id: str) -> None:
    _windows.setdefault(("draft", str(ticket_id)), deque()).append(_now())


def reset() -> None:
    _windows.clear()
