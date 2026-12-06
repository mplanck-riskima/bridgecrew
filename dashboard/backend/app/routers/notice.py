"""External notice endpoint — lets any process post a message to a Discord channel.

Authenticated with a dedicated NOTICE_API_KEY that unlocks nothing else.
"""

from __future__ import annotations

import hmac
import logging
import time
from collections import deque
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.config import settings

log = logging.getLogger(__name__)

router = APIRouter(tags=["notice"])

_bearer = HTTPBearer(auto_error=False)

RATE_LIMIT = 30  # requests per window
RATE_WINDOW = 60.0  # seconds
MAX_CONTENT = 2000  # Discord message limit

_hits: deque[float] = deque()

_EMOJI = {"info": "ℹ️", "warn": "⚠️", "error": "🔴"}


def require_notice_key(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> None:
    """Accept only the dedicated notice key; the endpoint is disabled if unset."""
    if not settings.NOTICE_API_KEY:
        raise HTTPException(status_code=503, detail="Notice endpoint not configured")
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode(), settings.NOTICE_API_KEY.encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing notice key")


def _check_rate_limit() -> None:
    now = time.monotonic()
    while _hits and now - _hits[0] > RATE_WINDOW:
        _hits.popleft()
    if len(_hits) >= RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    _hits.append(now)


class NoticeBody(BaseModel):
    channel_id: str = Field(pattern=r"^\d{5,25}$")
    message: str = Field(min_length=1)
    level: Literal["info", "warn", "error"] = "info"
    source: str | None = Field(default=None, max_length=64)


def _format(body: NoticeBody) -> str:
    label = f" **[{body.source}]**" if body.source else ""
    text = f"{_EMOJI[body.level]}{label} {body.message}"
    return text if len(text) <= MAX_CONTENT else text[: MAX_CONTENT - 1] + "…"


@router.post("/notice", dependencies=[Depends(require_notice_key)])
async def post_notice(body: NoticeBody) -> dict:
    """Post a message to a Discord channel on behalf of an external system."""
    if not settings.DISCORD_TOKEN:
        raise HTTPException(status_code=503, detail="DISCORD_TOKEN not configured")
    _check_rate_limit()

    url = f"https://discord.com/api/v10/channels/{body.channel_id}/messages"
    headers = {"Authorization": f"Bot {settings.DISCORD_TOKEN}"}
    payload = {"content": _format(body), "allowed_mentions": {"parse": []}}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, headers=headers, json=payload)
    except Exception as exc:
        log.error("Notice dispatch failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"Discord request failed: {exc}")
    if resp.status_code not in (200, 201):
        log.error("Notice Discord error %s: %s", resp.status_code, resp.text)
        raise HTTPException(status_code=502, detail=f"Discord HTTP {resp.status_code}: {resp.text}")
    return {"status": "sent"}
