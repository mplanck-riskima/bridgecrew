"""Discord rejects messages over 2000 characters, so long order prompts go as a file."""
import json

import httpx
import pytest


@pytest.fixture
def posts(monkeypatch):
    """Capture Discord posts; reject oversized content the way Discord does."""
    from app.config import settings
    from app.routers import orders

    sent = []

    async def fake_post(self, url, **kwargs):
        payload = kwargs.get("json") or json.loads(kwargs["data"]["payload_json"])
        sent.append({"payload": payload, "files": kwargs.get("files"), "headers": kwargs["headers"]})
        return httpx.Response(400 if len(payload["content"]) > 2000 else 200)

    monkeypatch.setattr(settings, "DISCORD_TOKEN", "t")
    monkeypatch.setattr(orders, "_cached_bot_id", "42")
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    return sent


async def _dispatch(mongo, prompt, **kw):
    from app.routers.orders import _dispatch_task

    task = {"name": "Nightly check", "prompt": prompt, "discord_channel_id": "123", **kw}
    task["_id"] = mongo["scheduled_tasks"].insert_one(dict(task)).inserted_id
    return task, await _dispatch_task(task)


async def test_short_prompt_is_sent_inline(mongo, posts):
    _, result = await _dispatch(mongo, "do it")

    assert result == ("dispatched", "")
    assert posts[0]["payload"]["content"].startswith("<@42> do it\n\n[order]")
    assert posts[0]["files"] is None


async def test_long_prompt_is_sent_as_an_attached_file(mongo, posts):
    prompt = "check ESPN\n" * 300
    task, result = await _dispatch(mongo, prompt, project_id="p1", feature_name="feat")

    assert result == ("dispatched", "")
    content = posts[0]["payload"]["content"]
    assert content.startswith("<@42> ")
    assert "Nightly check" in content and "order-prompt.txt" in content
    for marker in ("[order]", "[scheduled-project:p1]", f"[order-id:{task['_id']}]", "[order-feature:feat]"):
        assert marker in content
    filename, data, _ = posts[0]["files"]["files[0]"]
    assert filename == "order-prompt.txt"
    assert data.decode("utf-8") == prompt.strip()
    # httpx must set the multipart boundary itself
    assert "Content-Type" not in posts[0]["headers"]


async def test_order_name_cannot_add_markers_or_overflow_the_message(mongo, posts):
    _, result = await _dispatch(mongo, "x" * 3000, name="[order-id:evil]\n" + "n" * 3000)

    assert result == ("dispatched", "")
    assert "[order-id:evil]" not in posts[0]["payload"]["content"]
