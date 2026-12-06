"""Background scheduler — evaluates cron expressions and auto-dispatches tasks."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.cron import CronTrigger

log = logging.getLogger(__name__)

_scheduler: AsyncIOScheduler | None = None


def get_scheduler() -> AsyncIOScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = AsyncIOScheduler(timezone="America/Los_Angeles")
    return _scheduler


async def _fire_task(task_id: str) -> None:
    """Load task from DB and dispatch. Called by APScheduler."""
    from bson import ObjectId

    from app.db import orders_col
    from app.routers.orders import _run_task

    task = orders_col().find_one({"_id": ObjectId(task_id)})
    if task is None:
        log.warning("Scheduled task %s not found in DB — skipping", task_id)
        return
    # Guard against the window between a disable mutation and the next reload_schedules() call
    if not task.get("enabled", False):
        log.warning("Task %s fired but is now disabled — skipping (reload pending)", task_id)
        return

    log.info("Auto-firing scheduled task: %s", task.get("name", task_id))
    status, detail = await _run_task(task)
    log.info("Task %s result: %s %s", task_id, status, detail)


async def _fire_maintainer(maintainer_id: str) -> None:
    """Load maintainer from DB and dispatch. Called by APScheduler."""
    from bson import ObjectId

    from app.db import project_maintainers_col
    from app.routers.maintainers import _run_maintainer

    task = project_maintainers_col().find_one({"_id": ObjectId(maintainer_id)})
    if task is None:
        log.warning("Maintainer %s not found in DB — skipping", maintainer_id)
        return
    if not task.get("enabled", False):
        log.warning("Maintainer %s fired but is disabled — skipping", maintainer_id)
        return

    log.info("Auto-firing maintainer: %s", task.get("name", maintainer_id))
    status, detail = await _run_maintainer(task)
    log.info("Maintainer %s result: %s %s", maintainer_id, status, detail)


_WEEKDAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")  # standard cron order: 0 = Sunday


def _weekday_number(text: str) -> int:
    text = text.lower()
    if text in _WEEKDAYS:
        return _WEEKDAYS.index(text)
    if text.isdigit() and int(text) <= 7:
        return int(text)
    raise ValueError(f"invalid weekday '{text}'")


def _weekdays(field: str) -> str:
    """Translate a standard cron weekday field into day names for APScheduler.

    APScheduler counts 0 as Monday, so numbers must never be passed through.
    """
    if field == "*":
        return "*"
    days: set[int] = set()
    for part in field.split(","):
        span, slash, step_text = part.partition("/")
        step = int(step_text) if slash else 1
        if step < 1:
            raise ValueError(f"invalid weekday step '{part}'")
        if span == "*":
            first, last = 0, 6
        else:
            low, dash, high = span.partition("-")
            first = _weekday_number(low)
            last = _weekday_number(high) if dash else (6 if slash else first)
            if high.lower() == "sun" and first > 0:
                last = 7  # "fri-sun" runs through to Sunday
        if first > last:
            raise ValueError(f"invalid weekday range '{part}'")
        days.update(day % 7 for day in range(first, last + 1, step))
    return ",".join(_WEEKDAYS[d] for d in sorted(days))


def cron_trigger(cron_expr: str) -> CronTrigger:
    """A 5-field cron expression, read the standard way, in Pacific time."""
    parts = cron_expr.split()
    if len(parts) != 5:
        raise ValueError(f"expected 5 fields, got {len(parts)}")
    minute, hour, day, month, day_of_week = parts
    return CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=_weekdays(day_of_week),
        timezone="America/Los_Angeles",
    )


def next_run_at(order_id: str) -> datetime | None:
    """When the scheduler will next fire this order, or None if it has no live job."""
    job = get_scheduler().get_job(order_id)
    return getattr(job, "next_run_time", None)


def reload_schedules() -> None:
    """Sync all enabled schedules from MongoDB into APScheduler.

    Safe to call at any time — removes all existing jobs and re-adds from DB.
    """
    from app.db import orders_col
    from app.order_time import as_utc

    scheduler = get_scheduler()

    # Remove all existing managed jobs
    for job in scheduler.get_jobs():
        job.remove()

    tasks = list(orders_col().find({"enabled": True}))
    for task in tasks:
        task_id = str(task["_id"])
        run_at = as_utc(task.get("run_at"))
        if run_at is not None:
            if task.get("last_run") is not None or task.get("completed_at") is not None:
                # Already ran: never re-add a job; make the DB state consistent.
                fix = {"enabled": False}
                if task.get("completed_at") is None:
                    fix["completed_at"] = as_utc(task["last_run"])
                orders_col().update_one({"_id": task["_id"]}, {"$set": fix})
                continue
            if run_at < datetime.now(UTC) - timedelta(hours=1):
                orders_col().update_one(
                    {"_id": task["_id"]},
                    {"$set": {"last_status": "missed", "enabled": False}},
                )
                log.warning("One-off order '%s' missed its run time %s", task.get("name"), run_at)
                continue
            scheduler.add_job(
                _fire_task,
                trigger=DateTrigger(run_date=run_at, timezone="UTC"),
                args=[task_id],
                id=task_id,
                name=task.get("name", task_id),
                replace_existing=True,
                misfire_grace_time=3600,
            )
            log.info("Scheduled one-off '%s' at %s", task.get("name"), run_at)
            continue
        cron_expr = (task.get("cron_expr") or "").strip()
        if not cron_expr:
            continue
        try:
            trigger = cron_trigger(cron_expr)
            scheduler.add_job(
                _fire_task,
                trigger=trigger,
                args=[task_id],
                id=task_id,
                name=task.get("name", task_id),
                replace_existing=True,
                misfire_grace_time=60,
            )
            log.info("Scheduled job '%s' (%s)", task.get("name"), cron_expr)
        except Exception as exc:
            log.warning("Skipping task %s — invalid cron '%s': %s", task_id, cron_expr, exc)

    # Load maintainer jobs
    from app.db import project_maintainers_col
    maintainers = list(project_maintainers_col().find({"enabled": True}))
    for maintainer in maintainers:
        m_id = str(maintainer["_id"])
        cron_expr = maintainer.get("cron_expr", "").strip()
        if not cron_expr:
            continue
        try:
            trigger = cron_trigger(cron_expr)
            scheduler.add_job(
                _fire_maintainer,
                trigger=trigger,
                args=[m_id],
                id=f"maintainer:{m_id}",
                name=maintainer.get("name", m_id),
                replace_existing=True,
                misfire_grace_time=60,
            )
            log.info("Scheduled maintainer '%s' (%s)", maintainer.get("name"), cron_expr)
        except Exception as exc:
            log.warning("Skipping maintainer %s — invalid cron '%s': %s", m_id, cron_expr, exc)

    log.info("Scheduler reload complete: %d job(s) active", len(scheduler.get_jobs()))


def start() -> None:
    """Start the scheduler and load initial jobs."""
    scheduler = get_scheduler()
    if not scheduler.running:
        scheduler.start()
        log.info("APScheduler started")
    reload_schedules()


def stop() -> None:
    """Gracefully shut down the scheduler."""
    scheduler = get_scheduler()
    if scheduler.running:
        scheduler.shutdown(wait=False)
        log.info("APScheduler stopped")
