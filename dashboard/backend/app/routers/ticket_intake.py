"""Ticket intake — lets outside systems file backlog tickets.

Authenticated with a dedicated TICKET_API_KEY that unlocks nothing else. The
ticket is never dispatched to an agent, and the response carries no ticket
contents, so the key cannot be used to read anything.
"""

from __future__ import annotations

import hmac
import time
from collections import deque
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, StringConstraints

from app import db, tickets as store
from app.config import settings
from app.routers.tickets import FeatureName, TicketDescription, TicketTitle

router = APIRouter(tags=["ticket-intake"])

_bearer = HTTPBearer(auto_error=False)

RATE_LIMIT = 30  # requests per window
RATE_WINDOW = 60.0  # seconds

_hits: deque[float] = deque()

Project = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Source = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
ExternalRef = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


def require_ticket_key(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> None:
    """Accept only the dedicated intake key; the endpoint is disabled if unset."""
    if not settings.TICKET_API_KEY:
        raise HTTPException(status_code=503, detail="Ticket intake not configured")
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode(), settings.TICKET_API_KEY.encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing ticket key")


def _check_rate_limit() -> None:
    now = time.monotonic()
    while _hits and now - _hits[0] > RATE_WINDOW:
        _hits.popleft()
    if len(_hits) >= RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    _hits.append(now)


class IntakeBody(BaseModel):
    project: Project  # name or project_id
    title: TicketTitle
    source: Source
    description: TicketDescription = ""
    external_ref: ExternalRef = ""
    feature_name: FeatureName = ""


@router.post("/ticket-intake", status_code=201, dependencies=[Depends(require_ticket_key)])
def file_ticket(body: IntakeBody, response: Response) -> dict:
    _check_rate_limit()
    projects = db.projects_col()
    project = projects.find_one({"project_id": body.project}) or projects.find_one({"name": body.project})
    if project is None or project.get("status") == "archived":
        raise HTTPException(status_code=404, detail="Unknown project")
    ticket, created = store.create_external_ticket(
        project["project_id"], body.title, body.description, body.source, body.external_ref, body.feature_name
    )
    if not created:
        response.status_code = 200
    return {"id": str(ticket["_id"]), "created": created}
