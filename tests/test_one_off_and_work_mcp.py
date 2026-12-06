from unittest.mock import patch

import httpx

import orders_mcp_server as m


def _status_error(code, **body):
    req = httpx.Request("POST", "http://x/api/tickets/t1/work")
    return httpx.HTTPStatusError(
        "err", request=req, response=httpx.Response(code, json=body, request=req)
    )


def test_create_order_run_at_only():
    with patch.object(m, "_api", return_value={"id": "o"}) as a:
        m.create_order("n", "p", run_at="2026-12-10T09:00", project_id="p1")
    body = a.call_args.kwargs["json"]
    assert body["run_at"] == "2026-12-10T09:00"
    assert body["cron_expr"] == ""
    assert body["project_id"] == "p1"


def test_create_order_cron_only():
    with patch.object(m, "_api", return_value={"id": "o"}) as a:
        m.create_order("n", "p", "0 9 * * *")
    body = a.call_args.kwargs["json"]
    assert body["cron_expr"] == "0 9 * * *"
    assert body["run_at"] == ""


def test_create_order_docstring():
    doc = m.create_order.__doc__
    assert "Pacific" in doc and "exactly one" in doc


def test_create_ticket_body():
    with patch.object(m, "_api", return_value={"id": "t1"}) as a:
        r = m.create_ticket("p1", "Title", "Desc", "chan")
    a.assert_called_once_with("post", "/api/tickets", json={
        "project_id": "p1", "title": "Title", "description": "Desc",
        "discord_channel_id": "chan", "reporter_name": "claude",
    })
    assert r == {"id": "t1", "ok": True}


def test_work_ticket_omits_empties():
    with patch.object(m, "_api", return_value={"order_id": "o"}) as a:
        r = m.work_ticket("t1")
    a.assert_called_once_with("post", "/api/tickets/t1/work", timeout=30, json={})
    assert r["ok"] is True


def test_work_ticket_full_body():
    with patch.object(m, "_api", return_value={"order_id": "o"}) as a:
        m.work_ticket("t1", run_at="2026-12-10T09:00", force=True, discord_channel_id="c")
    a.assert_called_once_with("post", "/api/tickets/t1/work", timeout=30, json={
        "run_at": "2026-12-10T09:00", "force": True, "discord_channel_id": "c",
    })


def test_work_ticket_errors_returned_not_raised():
    for code in (409, 422, 502):
        with patch.object(m, "_api", side_effect=_status_error(code, detail="boom")):
            r = m.work_ticket("t1")
        assert r["ok"] is False and r["status_code"] == code and r["detail"] == "boom"


def test_work_ticket_docstring():
    doc = m.work_ticket.__doc__
    assert "Pacific" in doc and "force" in doc and "in_progress" in doc


def test_work_ticket_timeout_30_and_unknown_outcome():
    with patch.object(m, "_api", side_effect=httpx.ReadTimeout("slow")) as a:
        r = m.work_ticket("t1")
    assert a.call_args.kwargs["timeout"] == 30
    assert r["ok"] is False and r["outcome_unknown"] is True
    assert "do NOT use force" in r["detail"] and "get_ticket" in r["detail"]


def test_work_ticket_uses_named_timeout_constant():
    assert m.WORK_TIMEOUT == 30
    with patch.object(m, "WORK_TIMEOUT", 7), patch.object(m, "_api", return_value={}) as a:
        m.work_ticket("t1")
    assert a.call_args.kwargs["timeout"] == 7


def test_work_ticket_non_json_2xx_is_outcome_unknown():
    with patch.object(m, "_api", side_effect=ValueError("not json")):
        r = m.work_ticket("t1")
    assert r["ok"] is False and r["outcome_unknown"] is True
    assert "get_ticket" in r["detail"] and "do NOT use force" in r["detail"]


def test_work_ticket_docstring_502_wording():
    doc = " ".join(m.work_ticket.__doc__.split())
    assert "nothing was changed" not in doc
    assert "dispatch reported failure; check the project thread (and get_ticket) before retrying" in doc
