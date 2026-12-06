import json
import time
from datetime import datetime, timezone

from core import usage_tracker as ut


def _write(home, name, data):
    d = home / "state"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(data), encoding="utf-8")


def test_unified_windows_event_parsed(tmp_path):
    fut = time.time() + 3600
    ut.record_rate_limit_event({
        "rateLimitType": "five_hour", "resetsAt": fut,
        "unifiedWindows": {"five_hour": {"utilization": 0.11, "resetsAt": fut},
                           "seven_day": {"utilization": 0.25, "resetsAt": fut + 9999}},
    }, tmp_path)
    rl = ut.get_rate_limits(tmp_path)
    assert round(rl.five_hour_pct) == 11
    assert round(rl.seven_day_pct) == 25
    assert rl.as_of is not None


def test_expired_statusline_reading_is_discarded(tmp_path):
    _write(tmp_path, "rate_limits.json", {
        "five_hour": {"used_percentage": 61, "resets_at": time.time() - 100}})
    rl = ut.get_rate_limits(tmp_path)
    assert rl.five_hour_pct is None
    assert ut.rate_limits_stale(rl)


def test_newer_source_wins(tmp_path):
    fut = time.time() + 3600
    _write(tmp_path, "rate_limits.json", {
        "five_hour": {"used_percentage": 61, "resets_at": fut}})
    old = time.time() - 1000
    import os
    os.utime(tmp_path / "state" / "rate_limits.json", (old, old))
    ut.record_rate_limit_event({"rateLimitType": "five_hour", "resetsAt": fut,
                                "unifiedWindows": {"five_hour": {"utilization": 0.2, "resetsAt": fut}}}, tmp_path)
    assert round(ut.get_rate_limits(tmp_path).five_hour_pct) == 20


def test_fresh_complete_data_not_stale(tmp_path):
    fut = time.time() + 3600
    ut.record_rate_limit_event({"rateLimitType": "five_hour", "resetsAt": fut, "unifiedWindows": {
        "five_hour": {"utilization": 0.1, "resetsAt": fut},
        "seven_day": {"utilization": 0.1, "resetsAt": fut}}}, tmp_path)
    assert not ut.rate_limits_stale(ut.get_rate_limits(tmp_path))
