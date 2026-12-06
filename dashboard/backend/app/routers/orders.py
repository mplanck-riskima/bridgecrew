"""Scheduled order CRUD and dispatch endpoints."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta

import httpx
from bson import ObjectId
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import scheduler as sched
from app.config import settings
from app.db import orders_col, prompt_templates_col
from app.models.ticket import FeatureName
from app.order_time import as_utc, iso_z, parse_run_at

log = logging.getLogger(__name__)

DISCORD_MESSAGE_LIMIT = 2000
PROMPT_FILENAME = "order-prompt.txt"

router = APIRouter(tags=["orders"])


def is_one_off(order: dict) -> bool:
    """True when the order runs once at ``run_at`` instead of on a cron schedule."""
    return bool(order.get("run_at"))


def _serialize(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    doc["run_at"] = iso_z(doc.get("run_at"))
    doc["completed_at"] = iso_z(doc.get("completed_at"))
    doc.setdefault("cron_expr", "")
    doc["next_run_at"] = iso_z(sched.next_run_at(doc["id"])) if doc.get("enabled") else None
    return doc


class OrderCreate(BaseModel):
    name: str
    project_id: str = ""
    prompt: str
    prompt_template_id: str = ""
    discord_channel_id: str = ""
    cron_expr: str = ""
    run_at: str = ""
    enabled: bool = True
    feature_name: FeatureName = ""


class OrderUpdate(BaseModel):
    name: str | None = None
    project_id: str | None = None
    prompt: str | None = None
    prompt_template_id: str | None = None
    discord_channel_id: str | None = None
    cron_expr: str | None = None
    run_at: str | None = None
    enabled: bool | None = None
    feature_name: FeatureName | None = None


@router.get("/orders")
def list_orders() -> list[dict]:
    """Return all scheduled orders."""
    return [_serialize(doc) for doc in orders_col().find()]


def _parse_run_at_or_422(value: str) -> datetime:
    try:
        return parse_run_at(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/orders", status_code=201)
async def create_order(body: OrderCreate) -> dict:
    """Create a new scheduled order (recurring via cron_expr, or one-time via run_at)."""
    cron_expr = body.cron_expr.strip()
    run_at_raw = body.run_at.strip()
    if bool(cron_expr) == bool(run_at_raw):
        raise HTTPException(status_code=422, detail="Provide exactly one of cron_expr or run_at")
    run_at = None
    if run_at_raw:
        run_at = _parse_run_at_or_422(run_at_raw)
        if run_at < datetime.now(UTC) - timedelta(seconds=60):
            raise HTTPException(status_code=422, detail="run_at is in the past")
    doc = {
        "name": body.name,
        "project_id": body.project_id,
        "prompt": body.prompt,
        "prompt_template_id": body.prompt_template_id,
        "discord_channel_id": body.discord_channel_id,
        "cron_expr": cron_expr,
        "run_at": run_at,
        "completed_at": None,
        "enabled": body.enabled,
        "feature_name": body.feature_name,
        "last_run": None,
        "last_status": "unknown",
    }
    result = orders_col().insert_one(doc)
    doc["_id"] = result.inserted_id
    sched.reload_schedules()
    return _serialize(doc)


@router.put("/orders/{order_id}")
async def update_order(order_id: str, body: OrderUpdate) -> dict:
    """Update a scheduled order. Validated on the merged (existing + patch) document."""
    try:
        oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid order ID")

    patch = body.model_dump(exclude_none=True)
    if not patch:
        raise HTTPException(status_code=400, detail="No fields to update")

    existing = orders_col().find_one({"_id": oid})
    if existing is None:
        raise HTTPException(status_code=404, detail="Order not found")

    updates = dict(patch)
    now = datetime.now(UTC)

    new_run_at = None
    run_at_changed = False
    if "run_at" in patch:
        raw = patch["run_at"].strip()
        if raw:
            new_run_at = _parse_run_at_or_422(raw)
            old_run_at = as_utc(existing.get("run_at"))
            unchanged = old_run_at is not None and abs(new_run_at - old_run_at) < timedelta(milliseconds=1)
            if not unchanged and new_run_at < now - timedelta(seconds=60):
                raise HTTPException(status_code=422, detail="run_at is in the past")
            run_at_changed = not unchanged
        updates["run_at"] = new_run_at
    if "cron_expr" in patch:
        updates["cron_expr"] = patch["cron_expr"].strip()

    merged = {**existing, **updates}
    if bool((merged.get("cron_expr") or "").strip()) == bool(merged.get("run_at")):
        raise HTTPException(status_code=422, detail="Exactly one of cron_expr or run_at must be set")

    if is_one_off(merged):
        if patch.get("enabled") is True and (existing.get("completed_at") or existing.get("last_status") == "missed"):
            if new_run_at is None or new_run_at <= now:
                raise HTTPException(status_code=422, detail="Order already completed or missed: set a new run_at in the future to re-enable")
        if run_at_changed:
            # A new (or first) run time starts a fresh one-time run: drop any prior run
            # history so reload_schedules() doesn't treat it as already ran
            # (covers converting a recurring order that has a last_run).
            updates["completed_at"] = None
            updates["last_status"] = "unknown"
            updates["last_run"] = None
    else:
        # Recurring orders never complete: drop one-off completion state (e.g. after
        # converting a finished one-time order to recurring). Keep last_run.
        updates["completed_at"] = None
        if merged.get("last_status") in ("missed", "superseded"):
            updates["last_status"] = "unknown"

    orders_col().update_one({"_id": oid}, {"$set": updates})
    doc = orders_col().find_one({"_id": oid})
    sched.reload_schedules()
    return _serialize(doc)


@router.delete("/orders/{order_id}", status_code=204)
async def delete_order(order_id: str) -> None:
    """Delete a scheduled order."""
    try:
        oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid order ID")
    result = orders_col().delete_one({"_id": oid})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Order not found")
    sched.reload_schedules()


async def _run_task(task: dict) -> tuple[str, str]:
    """Core dispatch logic shared by manual trigger and the scheduler.

    An enabled one-off order (``run_at``) is claimed (disabled, ``completed_at`` set)
    atomically BEFORE dispatch; a lost claim returns ("skipped", "already claimed").
    After any outcome ``last_run``/``last_status`` are recorded.
    Returns (status, detail).
    """
    one_off = is_one_off(task)
    claimed = False
    if one_off and task.get("enabled"):
        # Claim before dispatch (at-most-once): disabling first means a concurrent
        # run or a reload_schedules() mid-dispatch cannot fire this order again.
        now = datetime.now(UTC)
        claim = orders_col().find_one_and_update(
            {"_id": task["_id"], "enabled": True},
            {"$set": {"enabled": False, "completed_at": now}},
        )
        if claim is None:
            return "skipped", "already claimed"
        claimed = True
    status, detail = await _dispatch_task(task)
    if one_off:
        now = datetime.now(UTC)
        fields = {"last_run": now, "last_status": status}
        if not claimed and not task.get("completed_at"):
            fields["completed_at"] = now
        orders_col().update_one({"_id": task["_id"]}, {"$set": fields})
    return status, detail


async def _dispatch_task(task: dict) -> tuple[str, str]:
    """Build the order prompt and post it to Discord. Returns (status, detail)."""
    prompt = task.get("prompt", "").strip()
    if not prompt:
        return "skipped", "no prompt configured"

    bot_id = await _get_bot_id()
    if not bot_id and task.get("ticket_id"):
        # The bot ignores its own [order] posts unless they mention it, so a
        # mention-less ticket work order would never run: report failure.
        return "failed", "could not resolve the bot's Discord user id (work order would be ignored)"
    mention = f"<@{bot_id}> " if bot_id else ""
    if task.get("prompt_template_id"):
        tmpl = prompt_templates_col().find_one({"_id": ObjectId(task["prompt_template_id"])}, {"name": 1})
        if tmpl is None:
            log.warning("Order '%s': prompt_template_id %s not found in DB — no persona will be sent", task.get("name"), task["prompt_template_id"])
        persona_name = (tmpl.get("name") or "").strip() if tmpl else ""
        persona_suffix = f"|{persona_name}" if persona_name else ""
        persona_marker = f"\n[persona:{task['prompt_template_id']}{persona_suffix}]"
        persona_label_marker = f"\n[persona-label:{persona_name}]" if persona_name else ""
        log.info("Order '%s': dispatching with persona '%s'", task.get("name"), persona_name or "(name unknown)")
    else:
        log.info("Order '%s': no prompt_template_id set — dispatching without persona", task.get("name"))
        persona_marker = ""
        persona_label_marker = ""
    project_marker = f"\n[scheduled-project:{task['project_id']}]" if task.get("project_id") else ""
    order_id_marker = f"\n[order-id:{str(task['_id'])}]"
    feature = task.get("feature_name") or ""
    if any(c in feature for c in "[]\r\n"):  # stored before names were checked
        log.warning("Order '%s': feature name would break the markers; sending without it", task.get("name"))
        feature = ""
    order_feature_marker = f"\n[order-feature:{feature}]" if feature else ""
    markers = (
        f"\n\n[order]"
        f"{persona_marker}{persona_label_marker}{project_marker}"
        f"{order_id_marker}{order_feature_marker}"
    )
    full_prompt = f"{mention}{prompt}{markers}"
    attachment = None
    if len(full_prompt) > DISCORD_MESSAGE_LIMIT:
        # The bot hands attached files to the agent, so the message only needs to point there.
        name = re.sub(r"[\[\]\r\n]+", " ", task.get("name") or "").strip()[:100]
        attachment = (PROMPT_FILENAME, prompt)
        full_prompt = (
            f"{mention}Order \"{name}\": the full instructions are in the attached "
            f"{PROMPT_FILENAME}. Read that file and carry them out.{markers}"
        )

    channel_id = task.get("discord_channel_id") or settings.DISCORD_CHANNEL_ID
    if not channel_id:
        return "failed", "no discord_channel_id and DISCORD_CHANNEL_ID not configured"

    extra = {"attachment": attachment} if attachment else {}
    status, detail = await _dispatch_to_discord(channel_id, full_prompt, **extra)

    orders_col().update_one(
        {"_id": task["_id"]},
        {"$set": {"last_run": datetime.now(UTC), "last_status": status}},
    )
    return status, detail


@router.post("/orders/{order_id}/trigger")
async def trigger_order(order_id: str) -> dict:
    """Manually fire a scheduled order."""
    try:
        oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid order ID")

    task = orders_col().find_one({"_id": oid})
    if task is None:
        raise HTTPException(status_code=404, detail="Order not found")

    if not task.get("prompt", "").strip():
        raise HTTPException(status_code=400, detail="Order has no prompt configured")

    status, detail = await _run_task(task)
    channel_id = task.get("discord_channel_id") or settings.DISCORD_CHANNEL_ID or ""
    result: dict = {"status": status, "channel_id": channel_id}
    if detail:
        result["detail"] = detail
    return result


_cached_bot_id: str | None = None


async def _get_bot_id() -> str:
    """Fetch and cache the bot's own Discord user ID via GET /users/@me."""
    global _cached_bot_id
    if _cached_bot_id:
        return _cached_bot_id
    if not settings.DISCORD_TOKEN:
        return ""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(
                "https://discord.com/api/v10/users/@me",
                headers={"Authorization": f"Bot {settings.DISCORD_TOKEN}"},
            )
        if resp.status_code == 200:
            _cached_bot_id = resp.json()["id"]
            log.info("Resolved bot ID: %s", _cached_bot_id)
            return _cached_bot_id
        log.warning("Failed to resolve bot ID: HTTP %s", resp.status_code)
    except Exception as exc:
        log.warning("Failed to resolve bot ID: %s", exc)
    return ""


async def _dispatch_to_discord(
    channel_id: str,
    content: str,
    suppress_mentions: bool = False,
    attachment: tuple[str, str] | None = None,
) -> tuple[str, str]:
    """POST a message to a Discord channel via the REST API.

    suppress_mentions=True sends allowed_mentions={"parse": []} so the message
    pings nobody (use for content that echoes untrusted text).
    attachment=(filename, text) uploads the text as a file with the message.
    Returns (status, detail) where status is 'dispatched', 'skipped', or 'failed'.
    """
    if not settings.DISCORD_TOKEN:
        log.warning("DISCORD_TOKEN not set — skipping Discord dispatch")
        return "skipped", "DISCORD_TOKEN not configured"

    url = f"https://discord.com/api/v10/channels/{channel_id}/messages"
    headers = {"Authorization": f"Bot {settings.DISCORD_TOKEN}"}  # httpx sets Content-Type
    payload: dict = {"content": content}
    if suppress_mentions:
        payload["allowed_mentions"] = {"parse": []}

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            if attachment:
                filename, text = attachment
                resp = await client.post(
                    url,
                    headers=headers,
                    data={"payload_json": json.dumps(payload)},
                    files={"files[0]": (filename, text.encode("utf-8"), "text/plain")},
                )
            else:
                resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code in (200, 201):
            return "dispatched", ""
        detail = f"HTTP {resp.status_code}: {resp.text}"
        log.error("Discord API error %s: %s", resp.status_code, resp.text)
        return "failed", detail
    except Exception as exc:
        log.error("Discord dispatch failed: %s", exc)
        return "failed", str(exc)
