"""Time helpers for one-off (run_at) orders."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")


def parse_run_at(value: str, now: datetime | None = None) -> datetime:
    """Parse an ISO 8601 string into an aware UTC datetime.

    A naive value (no offset / Z) is interpreted as America/Los_Angeles.
    Raises ValueError for unparseable input. ``now`` is accepted for callers
    that want a deterministic clock; it does not affect parsing.
    """
    text = (value or "").strip()
    if not text:
        raise ValueError("run_at is empty")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid run_at '{value}': expected ISO 8601 datetime") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=PACIFIC)
    return parsed.astimezone(UTC)


def as_utc(value: datetime | None) -> datetime | None:
    """Treat naive datetimes (as returned by Mongo/mongomock) as UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def iso_z(value: datetime | None) -> str | None:
    """Serialise a datetime as an ISO string with a Z suffix, or None."""
    aware = as_utc(value)
    if aware is None:
        return None
    return aware.isoformat().replace("+00:00", "Z")
