"""Ticket and WhatsApp channel mapping endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import db, tickets as store
from app.models.ticket import TicketStatus

router = APIRouter(tags=["tickets"])


def _serialize(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    return doc


class TicketPatch(BaseModel):
    status: TicketStatus | None = None
    note: str = ""
    related_order_id: str | None = None


class ChannelBody(BaseModel):
    external_id: str
    kind: str
    project_id: str
    discord_channel_id: str


@router.get("/tickets")
def list_tickets(project_id: str | None = None, status: str | None = None) -> list[dict]:
    query: dict = {}
    if project_id:
        query["project_id"] = project_id
    if status:
        query["status"] = status
    return [_serialize(d) for d in db.tickets_col().find(query)]


@router.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: str) -> dict:
    try:
        return _serialize(store.get_ticket(ticket_id))
    except store.TicketNotFound:
        raise HTTPException(status_code=404, detail="Ticket not found")


@router.patch("/tickets/{ticket_id}")
def patch_ticket(ticket_id: str, body: TicketPatch) -> dict:
    try:
        if body.status is None:
            doc = store.get_ticket(ticket_id)
            if body.related_order_id:
                doc = store.set_status(
                    ticket_id, TicketStatus(doc["status"]), body.note, body.related_order_id
                )
            return _serialize(doc)
        return _serialize(
            store.set_status(ticket_id, body.status, body.note, body.related_order_id or "")
        )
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
