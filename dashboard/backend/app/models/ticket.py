"""Ticket models for WhatsApp client feedback."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints


def _now() -> datetime:
    return datetime.now(UTC)


# Sources with no WhatsApp contact: never auto-dispatched and never replied to.
NO_WHATSAPP_SOURCES = ("discord", "external")


# Goes into an "[order-feature:...]" marker, so no brackets or newlines.
FeatureName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100, pattern=r"^[^\[\]\r\n]*$")]


class TicketStatus(StrEnum):
    BACKLOG = "backlog"
    NEW = "new"
    TRIAGED = "triaged"
    IN_PROGRESS = "in_progress"
    WAITING_OWNER = "waiting_owner"
    RESOLVED = "resolved"
    CLOSED = "closed"


class Reporter(BaseModel):
    name: str = ""
    phone: str = ""


class ReplyDraft(BaseModel):
    id: str = ""
    text: str
    status: Literal["pending", "approved", "rejected", "sending", "send_unknown", "sent"] = "pending"
    created_at: datetime = Field(default_factory=_now)


class HistoryEntry(BaseModel):
    at: datetime = Field(default_factory=_now)
    kind: str = "note"
    text: str = ""
    status: str | None = None


class Ticket(BaseModel):
    project_id: str
    title: str
    body: str
    status: TicketStatus = TicketStatus.NEW
    reporter: Reporter
    source_type: Literal["group", "dm", "discord", "external"]
    source_id: str
    whatsapp_message_ids: list[str] = Field(default_factory=list)
    discord_channel_id: str = ""
    created_by: str = ""
    related_order_id: str | None = None
    feature_name: str = ""
    external_ref: str = ""
    reply_drafts: list[ReplyDraft] = Field(default_factory=list)
    history: list[HistoryEntry] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)
