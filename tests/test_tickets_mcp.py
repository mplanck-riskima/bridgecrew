from unittest.mock import patch

import httpx
import pytest

import orders_mcp_server as m


def _status_error(code, **body):
    req = httpx.Request("POST", "http://x/api/tickets/t1/reply")
    return httpx.HTTPStatusError(
        "err", request=req, response=httpx.Response(code, json=body, request=req)
    )


def test_list_tickets_filters():
    with patch.object(m, "_api", return_value=[{"id": "t"}]) as a:
        assert m.list_tickets("p1", "new") == [{"id": "t"}]
    a.assert_called_once_with("get", "/api/tickets", params={"project_id": "p1", "status": "new"})


def test_list_tickets_omits_empty():
    with patch.object(m, "_api", return_value=None) as a:
        assert m.list_tickets("p1", "") == []
    a.assert_called_once_with("get", "/api/tickets", params={"project_id": "p1"})


def test_get_ticket():
    with patch.object(m, "_api", return_value={"id": "t1"}) as a:
        assert m.get_ticket("t1") == {"id": "t1"}
    a.assert_called_once_with("get", "/api/tickets/t1")


def test_update_ticket_omits_empty():
    with patch.object(m, "_api", return_value={"id": "t1"}) as a:
        m.update_ticket("t1", status="resolved", note="", related_order_id="")
    a.assert_called_once_with("patch", "/api/tickets/t1", json={"status": "resolved"})


def test_update_ticket_all():
    with patch.object(m, "_api", return_value={}) as a:
        m.update_ticket("t1", "open", "n", "o1")
    a.assert_called_once_with(
        "patch", "/api/tickets/t1",
        json={"status": "open", "note": "n", "related_order_id": "o1"},
    )


def test_reply_success():
    with patch.object(m, "_api", return_value={"sent": True}) as a:
        r = m.reply_to_ticket("t1", "hi")
    a.assert_called_once_with("post", "/api/tickets/t1/reply", json={"text": "hi"})
    assert r == {"sent": True, "ok": True}


def test_reply_502_delivery_unknown_body_preserved():
    err = _status_error(502, detail="boom", delivery_unknown=True)
    with patch.object(m, "_api", side_effect=err):
        r = m.reply_to_ticket("t1", "hi")
    assert r == {"ok": False, "status_code": 502, "detail": "boom", "delivery_unknown": True}


def test_reply_409():
    with patch.object(m, "_api", side_effect=_status_error(409, detail="window")):
        r = m.reply_to_ticket("t1", "hi")
    assert r["ok"] is False and r["status_code"] == 409 and r["detail"] == "window"


def test_error_non_json_body():
    req = httpx.Request("POST", "http://x")
    err = httpx.HTTPStatusError("e", request=req, response=httpx.Response(500, text="oops", request=req))
    with patch.object(m, "_api", side_effect=err):
        r = m.approve_reply_draft("t1", "d1")
    assert r == {"ok": False, "status_code": 500, "detail": "oops"}


def test_approve_without_and_with_text():
    with patch.object(m, "_api", return_value={}) as a:
        m.approve_reply_draft("t1", "d1")
    a.assert_called_once_with("post", "/api/tickets/t1/drafts/d1/approve", json={})
    with patch.object(m, "_api", return_value={}) as a:
        m.approve_reply_draft("t1", "d1", "edited")
    a.assert_called_once_with("post", "/api/tickets/t1/drafts/d1/approve", json={"text": "edited"})


def test_reject():
    with patch.object(m, "_api", return_value={"status": "rejected"}) as a:
        r = m.reject_reply_draft("t1", "d1")
    a.assert_called_once_with("post", "/api/tickets/t1/drafts/d1/reject")
    assert r == {"status": "rejected", "ok": True}


def test_reject_error():
    with patch.object(m, "_api", side_effect=_status_error(409, detail="not pending")):
        r = m.reject_reply_draft("t1", "d1")
    assert r == {"ok": False, "status_code": 409, "detail": "not pending"}


def test_channels():
    with patch.object(m, "_api", return_value=None) as a:
        assert m.list_whatsapp_channels() == []
    a.assert_called_once_with("get", "/api/whatsapp/channels")


def test_map_channel():
    with patch.object(m, "_api", return_value={"ok": 1}) as a:
        m.map_whatsapp_channel("g@g.us", "group", "p1", "123")
    a.assert_called_once_with(
        "put", "/api/whatsapp/channels",
        json={"external_id": "g@g.us", "kind": "group", "project_id": "p1", "discord_channel_id": "123"},
    )


def test_reply_read_timeout_is_delivery_unknown():
    with patch.object(m, "_api", side_effect=httpx.ReadTimeout("t")):
        r = m.reply_to_ticket("t1", "hi")
    assert r["ok"] is False and r["delivery_unknown"] is True
    assert "do NOT retry" in r["detail"]


def test_approve_connect_error_is_delivery_unknown():
    with patch.object(m, "_api", side_effect=httpx.ConnectError("c")):
        r = m.approve_reply_draft("t1", "d1")
    assert r["ok"] is False and r["delivery_unknown"] is True


def test_reject_request_error_raises():
    with patch.object(m, "_api", side_effect=httpx.ReadTimeout("t")):
        with pytest.raises(httpx.ReadTimeout):
            m.reject_reply_draft("t1", "d1")


def test_server_body_cannot_overwrite_ok_status():
    err = _status_error(409, ok=True, status_code=200, detail="x")
    with patch.object(m, "_api", side_effect=err):
        r = m.reply_to_ticket("t1", "hi")
    assert r["ok"] is False and r["status_code"] == 409
