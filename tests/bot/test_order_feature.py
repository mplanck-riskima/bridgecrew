"""Scheduled orders naming a feature: completed or agent-held features are ignored."""
from unittest.mock import AsyncMock, MagicMock

import pytest

import core.agents
import core.mcp_client
import discord_cogs.claude_prompt as cp
from core.state import update_project_state


class _Captured(Exception):
    pass


async def _session_used(fake_bot, monkeypatch, *, status="active", held=()):
    bot, project, tmp_path = fake_bot
    project_dir = tmp_path / project.name
    update_project_state(project_dir, lambda s: s.update({"default_session_id": "thread-sess"}))
    feature = {"name": "billing", "status": status, "session_id": "billing-sess",
               "sessions": [{"session_id": "billing-sess", "status": status}]}
    monkeypatch.setattr(core.mcp_client, "get_features", AsyncMock(return_value=[feature]))
    monkeypatch.setattr(core.mcp_client, "get_session_feature", AsyncMock(return_value=None))

    async def _held(_dir):
        return set(held)
    monkeypatch.setattr(core.agents, "agent_held_features", _held)

    cog = cp.ClaudePromptCog(bot)
    seen = {}

    async def _fake_stream(**kwargs):
        seen.update(kwargs)
        raise _Captured
    monkeypatch.setattr(cog, "_run_stream", _fake_stream)
    message = MagicMock()
    message.id = 1
    message.channel.id = project.thread_id
    message.channel.send = AsyncMock()
    item = cp.QueuedPrompt(message=message, prompt="do it\n[order]\n[order-feature:billing]",
                           project=project, attachments=[])
    with pytest.raises(_Captured):
        await cog._process_prompt(item)
    return seen["session_id"]


async def test_open_feature_runs_in_its_session(fake_bot, monkeypatch):
    assert await _session_used(fake_bot, monkeypatch) == "billing-sess"


async def test_completed_feature_is_not_reopened(fake_bot, monkeypatch):
    assert await _session_used(fake_bot, monkeypatch, status="completed") == "thread-sess"


async def test_agent_held_feature_is_not_taken_over(fake_bot, monkeypatch):
    assert await _session_used(fake_bot, monkeypatch, held=["billing"]) == "thread-sess"
