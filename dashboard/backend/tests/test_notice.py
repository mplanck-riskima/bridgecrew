"""Tests for the POST /api/notice endpoint."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.routers import notice

NOTICE_KEY = "test-notice-key-67890"
HEADERS = {"Authorization": f"Bearer {NOTICE_KEY}"}
BODY = {"channel_id": "123456789", "message": "Momence timed out", "level": "error", "source": "mom-school"}

client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _configure(monkeypatch):
    monkeypatch.setattr(settings, "NOTICE_API_KEY", NOTICE_KEY)
    monkeypatch.setattr(settings, "DISCORD_TOKEN", "fake-token")
    notice._hits.clear()


def _mock_post(status: int = 200, text: str = ""):
    resp = AsyncMock()
    resp.status_code = status
    resp.text = text
    client_mock = AsyncMock()
    client_mock.__aenter__.return_value.post = AsyncMock(return_value=resp)
    return patch("app.routers.notice.httpx.AsyncClient", return_value=client_mock), client_mock


def test_missing_key_is_401():
    assert client.post("/api/notice", json=BODY).status_code == 401


def test_wrong_key_is_401():
    r = client.post("/api/notice", json=BODY, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_shared_api_key_not_accepted():
    r = client.post("/api/notice", json=BODY, headers={"Authorization": "Bearer test-api-key-12345"})
    assert r.status_code == 401


def test_unconfigured_key_disables_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "NOTICE_API_KEY", "")
    assert client.post("/api/notice", json=BODY, headers=HEADERS).status_code == 503


def test_notice_key_does_not_unlock_dashboard():
    assert client.get("/api/projects", headers=HEADERS).status_code == 401


def test_validation_requires_channel_and_message():
    assert client.post("/api/notice", json={"message": "x"}, headers=HEADERS).status_code == 422
    assert client.post("/api/notice", json={"channel_id": "1"}, headers=HEADERS).status_code == 422
    assert client.post("/api/notice", json={"channel_id": "abc", "message": "x"}, headers=HEADERS).status_code == 422
    bad = {**BODY, "level": "panic"}
    assert client.post("/api/notice", json=bad, headers=HEADERS).status_code == 422


def test_success_posts_formatted_message():
    patcher, mock = _mock_post()
    with patcher:
        r = client.post("/api/notice", json=BODY, headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == {"status": "sent"}
    call = mock.__aenter__.return_value.post.call_args
    assert call.args[0].endswith("/channels/123456789/messages")
    payload = call.kwargs["json"]
    assert "[mom-school]" in payload["content"]
    assert "Momence timed out" in payload["content"]
    assert payload["content"].startswith("🔴")
    assert payload["allowed_mentions"] == {"parse": []}


def test_long_message_truncated_to_2000():
    patcher, mock = _mock_post()
    with patcher:
        r = client.post("/api/notice", json={**BODY, "message": "x" * 5000}, headers=HEADERS)
    assert r.status_code == 200
    content = mock.__aenter__.return_value.post.call_args.kwargs["json"]["content"]
    assert len(content) <= 2000


def test_discord_failure_is_502():
    patcher, _ = _mock_post(status=403, text="Missing Access")
    with patcher:
        r = client.post("/api/notice", json=BODY, headers=HEADERS)
    assert r.status_code == 502
    assert "Missing Access" in r.json()["detail"]


def test_rate_limit():
    patcher, _ = _mock_post()
    with patcher:
        codes = [client.post("/api/notice", json=BODY, headers=HEADERS).status_code for _ in range(notice.RATE_LIMIT + 1)]
    assert codes[:-1] == [200] * notice.RATE_LIMIT
    assert codes[-1] == 429
