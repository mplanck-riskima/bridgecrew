"""Weekday fields follow standard cron (0 or 7 = Sunday), not APScheduler (0 = Monday)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import scheduler as sched

PT = ZoneInfo("America/Los_Angeles")
START = datetime(2026, 12, 6, 0, 0, tzinfo=PT)  # a Sunday


def _days(weekday_field: str) -> list[str]:
    """Weekdays the schedule fires on during the week starting Sunday 2026-12-06."""
    trigger = sched.cron_trigger(f"0 9 * * {weekday_field}")
    days, at = [], START
    while True:
        fire = trigger.get_next_fire_time(None, at)
        if fire >= START + timedelta(days=7):
            return days
        days.append(fire.strftime("%a").lower())
        at = fire + timedelta(minutes=1)


@pytest.mark.parametrize("field,expected", [
    ("1", ["mon"]),
    ("0", ["sun"]),
    ("7", ["sun"]),
    ("6", ["sat"]),
    ("1-5", ["mon", "tue", "wed", "thu", "fri"]),
    ("0,3", ["sun", "wed"]),
    ("5-7", ["sun", "fri", "sat"]),
    ("*", ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]),
    ("*/2", ["sun", "tue", "thu", "sat"]),
    ("1-5/2", ["mon", "wed", "fri"]),
    ("mon", ["mon"]),
    ("MON-FRI", ["mon", "tue", "wed", "thu", "fri"]),
    ("fri-sun", ["sun", "fri", "sat"]),
])
def test_weekday_field(field, expected):
    assert _days(field) == expected


@pytest.mark.parametrize("bad", ["8", "5-1", "funday", "1-", "*/0", ""])
def test_invalid_weekday_field_is_rejected(bad):
    with pytest.raises(ValueError):
        sched.cron_trigger(f"0 9 * * {bad}")


def test_orders_are_scheduled_on_the_standard_weekday(mongo, monkeypatch):
    from app import db

    monkeypatch.setattr(db, "orders_col", lambda: mongo["orders"])
    monkeypatch.setattr(db, "project_maintainers_col", lambda: mongo["maintainers"])
    oid = str(mongo["orders"].insert_one({"name": "w", "enabled": True, "cron_expr": "0 18 * * 1"}).inserted_id)
    mid = str(mongo["maintainers"].insert_one({"name": "m", "enabled": True, "cron_expr": "0 9 * * 0"}).inserted_id)
    sched._scheduler = None
    try:
        sched.reload_schedules()
        for job_id, weekday in ((oid, "Monday"), (f"maintainer:{mid}", "Sunday")):
            trigger = sched.get_scheduler().get_job(job_id).trigger
            assert trigger.get_next_fire_time(None, START).strftime("%A") == weekday
    finally:
        sched._scheduler = None
