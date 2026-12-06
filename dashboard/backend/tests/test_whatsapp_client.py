import hashlib
import hmac
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app import whatsapp
from app.config import settings


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", "shh")
    monkeypatch.setattr(settings, "WHATSAPP_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "999")
    monkeypatch.setattr(settings, "WHATSAPP_API_VERSION", "v21.0")


def _resp(status=200, text="", data=None):
    r = MagicMock()
    r.status_code = status
    r.text = text
    r.json = MagicMock(return_value=data if data is not None else {})
    return r


def _patched(resp=None, exc=None):
    client = MagicMock()
    client.post = AsyncMock(return_value=resp, side_effect=exc)
    cls = MagicMock()
    cls.return_value.__aenter__ = AsyncMock(return_value=client)
    cls.return_value.__aexit__ = AsyncMock(return_value=False)
    return cls, client


def test_verify_signature_accepts_valid_hmac():
    body = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"shh", body, hashlib.sha256).hexdigest()
    assert whatsapp.verify_signature(body, sig) is True


def test_verify_signature_rejects_bad_or_missing_header():
    body = b"x"
    assert whatsapp.verify_signature(body, None) is False
    assert whatsapp.verify_signature(body, "") is False
    assert whatsapp.verify_signature(body, "sha256=deadbeef") is False
    assert whatsapp.verify_signature(body, "nope") is False


@pytest.mark.asyncio
async def test_send_text_dm_payload():
    cls, client = _patched(_resp(200, data={"messages": [{"id": "wamid.XXX"}]}))
    with patch("app.whatsapp.httpx.AsyncClient", cls):
        mid = await whatsapp.send_text(to="1555", text="hi", is_group=False)
    assert mid == "wamid.XXX"
    args, kwargs = client.post.call_args
    assert args[0] == "https://graph.facebook.com/v21.0/999/messages"
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
    assert kwargs["json"] == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "1555",
        "type": "text",
        "text": {"body": "hi"},
    }


@pytest.mark.asyncio
async def test_send_text_group_uses_recipient_type_group():
    cls, client = _patched(_resp(200, data={"messages": [{"id": "w"}]}))
    with patch("app.whatsapp.httpx.AsyncClient", cls):
        await whatsapp.send_text(to="grp", text="hi", is_group=True)
    assert client.post.call_args.kwargs["json"]["recipient_type"] == "group"


@pytest.mark.asyncio
async def test_send_text_raises_on_http_error():
    cls, _ = _patched(_resp(400, text="bad"))
    with patch("app.whatsapp.httpx.AsyncClient", cls):
        with pytest.raises(whatsapp.WhatsAppSendError) as ei:
            await whatsapp.send_text(to="1", text="x", is_group=False)
    assert ei.value.status == 400 and ei.value.detail == "bad"


@pytest.mark.asyncio
async def test_send_text_raises_on_network_error():
    cls, _ = _patched(exc=httpx.ConnectError("boom"))
    with patch("app.whatsapp.httpx.AsyncClient", cls):
        with pytest.raises(whatsapp.WhatsAppSendError) as ei:
            await whatsapp.send_text(to="1", text="x", is_group=False)
    assert ei.value.status == 0


def test_verify_signature_non_ascii_header_returns_false():
    assert whatsapp.verify_signature(b"{}", "sha256=caf\u00e9") is False


def test_send_error_detail_truncated_to_500():
    e = whatsapp.WhatsAppSendError(400, "x" * 2000)
    assert len(e.detail) == 500


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc,unknown",
    [
        (httpx.ConnectError("x"), False),
        (httpx.ConnectTimeout("x"), False),
        (httpx.PoolTimeout("x"), False),
        (httpx.ReadTimeout("x"), True),
        (httpx.WriteTimeout("x"), True),
        (httpx.RemoteProtocolError("x"), True),
    ],
)
async def test_send_text_classifies_network_errors(exc, unknown):
    cls, _ = _patched(exc=exc)
    with patch("app.whatsapp.httpx.AsyncClient", cls):
        with pytest.raises(whatsapp.WhatsAppSendError) as ei:
            await whatsapp.send_text(to="1", text="x", is_group=False)
    assert ei.value.delivery_unknown is unknown


@pytest.mark.asyncio
@pytest.mark.parametrize("status,unknown", [(400, False), (429, False), (500, True), (503, True)])
async def test_send_text_classifies_http_status(status, unknown):
    cls, _ = _patched(_resp(status, text="e"))
    with patch("app.whatsapp.httpx.AsyncClient", cls):
        with pytest.raises(whatsapp.WhatsAppSendError) as ei:
            await whatsapp.send_text(to="1", text="x", is_group=False)
    assert ei.value.delivery_unknown is unknown


@pytest.mark.asyncio
async def test_send_text_unparseable_2xx_is_unknown():
    cls, _ = _patched(_resp(200, text="ok", data={"nope": 1}))
    with patch("app.whatsapp.httpx.AsyncClient", cls):
        with pytest.raises(whatsapp.WhatsAppSendError) as ei:
            await whatsapp.send_text(to="1", text="x", is_group=False)
    assert ei.value.delivery_unknown is True


def test_send_error_defaults_delivery_known():
    assert whatsapp.WhatsAppSendError(400, "x").delivery_unknown is False
