from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

KEY = "known-test-key"
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def client(mongo, monkeypatch):
    import app.scheduler as sched_module
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "BRIDGECREW_API_KEY", KEY)
    sched_module._scheduler = None
    yield TestClient(app)
    sched_module._scheduler = None


def _future(hours=2):
    return (datetime.now(UTC) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _body(**kw):
    b = {"name": "o", "prompt": "do it", "discord_channel_id": "123"}
    b.update(kw)
    return b


def _job_ids():
    from app.scheduler import get_scheduler

    return [j.id for j in get_scheduler().get_jobs()]


def _insert(mongo, **kw):
    doc = {"name": "o", "prompt": "p", "project_id": "", "discord_channel_id": "123",
           "cron_expr": "", "enabled": True, "feature_name": "", "last_run": None,
           "last_status": "unknown"}
    doc.update(kw)
    return mongo["scheduled_tasks"].insert_one(doc).inserted_id


# --- parse_run_at -----------------------------------------------------------

def test_parse_run_at_naive_is_pacific():
    from app.order_time import parse_run_at

    assert parse_run_at("2030-01-02T09:00") == datetime(2030, 1, 2, 17, 0, tzinfo=UTC)


def test_parse_run_at_respects_offset():
    from app.order_time import parse_run_at

    assert parse_run_at("2030-01-02T09:00:00+02:00") == datetime(2030, 1, 2, 7, 0, tzinfo=UTC)
    assert parse_run_at("2030-01-02T09:00:00Z") == datetime(2030, 1, 2, 9, 0, tzinfo=UTC)


def test_parse_run_at_invalid_raises():
    from app.order_time import parse_run_at

    with pytest.raises(ValueError):
        parse_run_at("not a date")


# --- create / update --------------------------------------------------------

def test_create_requires_exactly_one_of_cron_or_run_at(client):
    assert client.post("/api/orders", json=_body(), headers=H).status_code == 422
    r = client.post("/api/orders", json=_body(cron_expr="0 9 * * *", run_at=_future()), headers=H)
    assert r.status_code == 422


def test_create_run_at_in_past_422(client):
    past = (datetime.now(UTC) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert client.post("/api/orders", json=_body(run_at=past), headers=H).status_code == 422


def test_create_one_off_ok_serialises_run_at(client):
    r = client.post("/api/orders", json=_body(run_at=_future()), headers=H)
    assert r.status_code == 201
    j = r.json()
    assert j["run_at"].endswith("Z") and j["completed_at"] is None
    assert j["cron_expr"] == ""
    listed = client.get("/api/orders", headers=H).json()[0]
    assert listed["run_at"] == j["run_at"]
    assert j["id"] in _job_ids()


def test_put_merged_state_validation(client):
    oid = client.post("/api/orders", json=_body(cron_expr="0 9 * * *"), headers=H).json()["id"]
    # both set
    assert client.put(f"/api/orders/{oid}", json={"run_at": _future()}, headers=H).status_code == 422
    # convert cron -> one-off
    r = client.put(f"/api/orders/{oid}", json={"run_at": _future(), "cron_expr": ""}, headers=H)
    assert r.status_code == 200
    assert r.json()["cron_expr"] == "" and r.json()["run_at"].endswith("Z")
    # clear both
    r = client.put(f"/api/orders/{oid}", json={"run_at": ""}, headers=H)
    assert r.status_code == 422
    # back to cron
    r = client.put(f"/api/orders/{oid}", json={"run_at": "", "cron_expr": "0 9 * * *"}, headers=H)
    assert r.status_code == 200 and r.json()["run_at"] is None


def test_enable_completed_one_off_requires_future_run_at(client, mongo):
    oid = _insert(mongo, run_at=datetime.now(UTC) - timedelta(hours=1), enabled=False,
                  completed_at=datetime.now(UTC), last_status="dispatched")
    assert client.put(f"/api/orders/{oid}", json={"enabled": True}, headers=H).status_code == 422
    past = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert client.put(f"/api/orders/{oid}", json={"enabled": True, "run_at": past}, headers=H).status_code == 422


def test_enable_completed_one_off_with_new_run_at_clears_completed_at(client, mongo):
    oid = _insert(mongo, run_at=datetime.now(UTC) - timedelta(hours=1), enabled=False,
                  completed_at=datetime.now(UTC), last_status="dispatched",
                  last_run=datetime.now(UTC))
    r = client.put(f"/api/orders/{oid}", json={"enabled": True, "run_at": _future()}, headers=H)
    assert r.status_code == 200
    j = r.json()
    assert j["completed_at"] is None and j["last_status"] == "unknown" and j["last_run"] is None
    assert j["enabled"] is True
    assert str(oid) in _job_ids()


# --- scheduler --------------------------------------------------------------

def test_reload_adds_date_job_for_enabled_future_one_off(client, mongo):
    from app.scheduler import get_scheduler, reload_schedules

    oid = _insert(mongo, run_at=datetime.now(UTC) + timedelta(hours=3))
    reload_schedules()
    jobs = {j.id: j for j in get_scheduler().get_jobs()}
    assert str(oid) in jobs
    assert jobs[str(oid)].misfire_grace_time == 3600
    assert type(jobs[str(oid)].trigger).__name__ == "DateTrigger"


def test_reload_marks_stale_one_off_missed(client, mongo):
    from app.scheduler import reload_schedules

    oid = _insert(mongo, run_at=datetime.now(UTC) - timedelta(hours=2))
    reload_schedules()
    doc = mongo["scheduled_tasks"].find_one({"_id": oid})
    assert doc["last_status"] == "missed" and doc["enabled"] is False
    assert str(oid) not in _job_ids()


def test_reload_skips_completed_one_off(client, mongo):
    from app.scheduler import reload_schedules

    oid = _insert(mongo, run_at=datetime.now(UTC) + timedelta(hours=3), enabled=False,
                  completed_at=datetime.now(UTC))
    reload_schedules()
    assert str(oid) not in _job_ids()


def test_reload_is_idempotent_single_job(client, mongo):
    from app.scheduler import reload_schedules

    oid = _insert(mongo, run_at=datetime.now(UTC) + timedelta(hours=3))
    reload_schedules()
    reload_schedules()
    assert _job_ids().count(str(oid)) == 1


# --- _run_task --------------------------------------------------------------

async def _run(mongo, monkeypatch, status="dispatched", **kw):
    from app.routers import orders

    async def fake_dispatch(channel_id, content, suppress_mentions=False):
        return status, ""

    async def fake_bot_id():
        return ""

    monkeypatch.setattr(orders, "_dispatch_to_discord", fake_dispatch)
    monkeypatch.setattr(orders, "_get_bot_id", fake_bot_id)
    oid = _insert(mongo, **kw)
    task = mongo["scheduled_tasks"].find_one({"_id": oid})
    result = await orders._run_task(task)
    return result, mongo["scheduled_tasks"].find_one({"_id": oid})


@pytest.mark.asyncio
async def test_run_task_disables_one_off_and_sets_completed_at(mongo, monkeypatch):
    res, doc = await _run(mongo, monkeypatch, run_at=datetime.now(UTC))
    assert res == ("dispatched", "")
    assert doc["enabled"] is False and doc["completed_at"] is not None
    assert doc["last_status"] == "dispatched" and doc["last_run"] is not None


@pytest.mark.asyncio
async def test_run_task_failed_dispatch_still_completes_one_off(mongo, monkeypatch):
    res, doc = await _run(mongo, monkeypatch, status="failed", run_at=datetime.now(UTC))
    assert res[0] == "failed"
    assert doc["enabled"] is False and doc["completed_at"] is not None
    assert doc["last_status"] == "failed"


@pytest.mark.asyncio
async def test_run_task_empty_prompt_one_off_still_completes(mongo, monkeypatch):
    res, doc = await _run(mongo, monkeypatch, prompt="  ", run_at=datetime.now(UTC))
    assert res[0] == "skipped"
    assert doc["enabled"] is False and doc["completed_at"] is not None
    assert doc["last_status"] == "skipped"


@pytest.mark.asyncio
async def test_run_task_cron_order_unchanged(mongo, monkeypatch):
    _, doc = await _run(mongo, monkeypatch, cron_expr="0 9 * * *")
    assert doc["enabled"] is True and "completed_at" not in doc
    assert doc["last_status"] == "dispatched"


def test_trigger_completed_one_off_runs_and_stays_disabled(client, mongo, monkeypatch):
    from app.routers import orders

    async def fake_dispatch(channel_id, content, suppress_mentions=False):
        return "dispatched", ""

    async def fake_bot_id():
        return ""

    monkeypatch.setattr(orders, "_dispatch_to_discord", fake_dispatch)
    monkeypatch.setattr(orders, "_get_bot_id", fake_bot_id)
    done = datetime.now(UTC) - timedelta(days=1)
    oid = _insert(mongo, run_at=done, enabled=False, completed_at=done)
    r = client.post(f"/api/orders/{oid}/trigger", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "dispatched"
    doc = mongo["scheduled_tasks"].find_one({"_id": oid})
    assert doc["enabled"] is False and doc["last_run"] is not None
    assert doc["last_status"] == "dispatched"


# --- claim-before-dispatch / review fixes -----------------------------------

@pytest.mark.asyncio
async def test_concurrent_claim_only_one_posts(mongo, monkeypatch):
    import asyncio

    from app.routers import orders

    calls = []

    async def fake_dispatch(channel_id, content, suppress_mentions=False):
        calls.append(content)
        await asyncio.sleep(0.01)
        return "dispatched", ""

    async def fake_bot_id():
        return ""

    monkeypatch.setattr(orders, "_dispatch_to_discord", fake_dispatch)
    monkeypatch.setattr(orders, "_get_bot_id", fake_bot_id)
    oid = _insert(mongo, run_at=datetime.now(UTC))
    task = mongo["scheduled_tasks"].find_one({"_id": oid})
    r1, r2 = await asyncio.gather(orders._run_task(dict(task)), orders._run_task(dict(task)))
    assert len(calls) == 1
    assert sorted([r1[0], r2[0]]) == ["dispatched", "skipped"]
    doc = mongo["scheduled_tasks"].find_one({"_id": oid})
    assert doc["enabled"] is False and doc["completed_at"] is not None


@pytest.mark.asyncio
async def test_reload_mid_dispatch_leaves_no_job(client, mongo, monkeypatch):
    from app.routers import orders
    from app.scheduler import reload_schedules

    seen = {}

    async def fake_dispatch(channel_id, content, suppress_mentions=False):
        reload_schedules()
        seen["ids"] = _job_ids()
        return "dispatched", ""

    async def fake_bot_id():
        return ""

    monkeypatch.setattr(orders, "_dispatch_to_discord", fake_dispatch)
    monkeypatch.setattr(orders, "_get_bot_id", fake_bot_id)
    oid = _insert(mongo, run_at=datetime.now(UTC) - timedelta(seconds=5))
    task = mongo["scheduled_tasks"].find_one({"_id": oid})
    await orders._run_task(task)
    assert str(oid) not in seen["ids"]


def test_unchanged_past_run_at_put_on_completed_one_off_ok(client, mongo):
    past = datetime.now(UTC) - timedelta(days=1)
    oid = _insert(mongo, run_at=past, enabled=False, completed_at=past, last_status="dispatched")
    iso = client.get("/api/orders", headers=H).json()[0]["run_at"]
    r = client.put(f"/api/orders/{oid}", json={"name": "renamed", "run_at": iso, "enabled": False}, headers=H)
    assert r.status_code == 200 and r.json()["name"] == "renamed"


def test_reload_disables_enabled_one_off_that_already_ran(client, mongo):
    from app.scheduler import reload_schedules

    oid = _insert(mongo, run_at=datetime.now(UTC) + timedelta(minutes=5), last_run=datetime.now(UTC))
    reload_schedules()
    doc = mongo["scheduled_tasks"].find_one({"_id": oid})
    assert doc["enabled"] is False and doc["completed_at"] is not None
    assert str(oid) not in _job_ids()


def test_enable_missed_one_off_requires_future_run_at(client, mongo):
    oid = _insert(mongo, run_at=datetime.now(UTC) - timedelta(hours=3), enabled=False, last_status="missed")
    assert client.put(f"/api/orders/{oid}", json={"enabled": True}, headers=H).status_code == 422
    r = client.put(f"/api/orders/{oid}", json={"enabled": True, "run_at": _future()}, headers=H)
    assert r.status_code == 200 and r.json()["last_status"] == "unknown"


# --- order-type conversion (final review fixes 1 & 2) ------------------------

def test_put_cron_to_one_off_resets_run_history_and_schedules(client, mongo):
    from app.scheduler import reload_schedules

    yesterday = datetime.now(UTC) - timedelta(days=1)
    oid = _insert(mongo, cron_expr="0 9 * * *", last_run=yesterday, last_status="dispatched")
    r = client.put(f"/api/orders/{oid}", json={"cron_expr": "", "run_at": _future(), "enabled": True}, headers=H)
    assert r.status_code == 200
    doc = mongo["scheduled_tasks"].find_one({"_id": oid})
    assert doc["last_run"] is None
    assert not doc.get("completed_at")
    assert doc["enabled"] is True
    assert doc["last_status"] == "unknown"
    reload_schedules()
    assert str(oid) in _job_ids()
    assert mongo["scheduled_tasks"].find_one({"_id": oid})["enabled"] is True


def test_put_changed_run_at_on_pending_one_off_resets_last_run(client, mongo):
    oid = _insert(mongo, run_at=datetime.now(UTC) + timedelta(hours=1),
                  last_run=datetime.now(UTC) - timedelta(days=2), last_status="dispatched")
    r = client.put(f"/api/orders/{oid}", json={"run_at": _future(5)}, headers=H)
    assert r.status_code == 200
    j = r.json()
    assert j["last_run"] is None and j["last_status"] == "unknown" and j["completed_at"] is None
    assert str(oid) in _job_ids()


@pytest.mark.parametrize("status", ["dispatched", "missed", "superseded"])
def test_put_completed_one_off_to_recurring_then_enable(client, mongo, status):
    past = datetime.now(UTC) - timedelta(days=1)
    oid = _insert(mongo, run_at=past, enabled=False, completed_at=past, last_run=past, last_status=status)
    r = client.put(f"/api/orders/{oid}", json={"cron_expr": "0 9 * * *", "run_at": ""}, headers=H)
    assert r.status_code == 200
    assert r.json()["completed_at"] is None
    r = client.put(f"/api/orders/{oid}", json={"enabled": True}, headers=H)
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is True and j["completed_at"] is None
    assert j["last_run"] is not None  # recurring keeps its run history
    expected = "unknown" if status in ("missed", "superseded") else status
    assert j["last_status"] == expected
    assert str(oid) in _job_ids()


def test_put_enable_with_cron_conversion_in_one_request(client, mongo):
    past = datetime.now(UTC) - timedelta(days=1)
    oid = _insert(mongo, run_at=past, enabled=False, completed_at=past, last_status="missed")
    r = client.put(f"/api/orders/{oid}", json={"cron_expr": "0 9 * * *", "run_at": "", "enabled": True}, headers=H)
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is True and j["completed_at"] is None and j["last_status"] == "unknown"
