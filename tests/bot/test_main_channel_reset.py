"""The main channel (the-bridge) has its own Claude session and /reset-context can clear it."""
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import discord_cogs.claude_prompt as cp
import discord_cogs.status as status_mod
from core.state import load_project_state, update_project_state
from discord_cogs.status import StatusCog


@pytest.fixture
def env(fake_bot, monkeypatch):
    bot, project, tmp_path = fake_bot
    bot_dir = tmp_path / "bot-repo"
    bot_dir.mkdir()
    monkeypatch.setattr(cp, "BOT_DIR", bot_dir, raising=False)
    monkeypatch.setattr(status_mod, "BOT_DIR", bot_dir, raising=False)
    prompt_cog = cp.ClaudePromptCog(bot)
    bot.cogs = {"ClaudePromptCog": prompt_cog}
    bot.get_cog = bot.cogs.get
    bot.notify_worker_done = AsyncMock()
    return type("E", (), dict(bot=bot, bot_dir=bot_dir, prompt_cog=prompt_cog, cog=StatusCog(bot)))


def _interaction(channel_id):
    inter = MagicMock()
    inter.channel = MagicMock(spec=discord.TextChannel)
    inter.channel.id = channel_id
    inter.channel.send = AsyncMock()
    inter.response = AsyncMock()
    return inter


class _Captured(Exception):
    pass


async def _main_prompt_kwargs(env, monkeypatch):
    seen = {}

    async def _fake_stream(**kwargs):
        seen.update(kwargs)
        raise _Captured

    monkeypatch.setattr(env.prompt_cog, "_run_stream", _fake_stream)
    message = MagicMock()
    message.id = 1
    message.channel.id = env.bot.project_manager.channel_id
    message.channel.send = AsyncMock()
    item = cp.QueuedPrompt(message=message, prompt="hi", project=None, attachments=[])
    with pytest.raises(_Captured):
        await env.prompt_cog._process_prompt(item)
    return seen


async def test_main_channel_uses_its_own_session_not_the_bot_projects(env, monkeypatch):
    update_project_state(env.bot_dir, lambda s: s.update(
        {"default_session_id": "proj-s", "main_channel_session_id": "main-s"}))
    kwargs = await _main_prompt_kwargs(env, monkeypatch)
    assert kwargs["session_id"] == "main-s"
    assert kwargs["main_session"] is True


async def test_main_channel_without_own_session_starts_fresh(env, monkeypatch):
    update_project_state(env.bot_dir, lambda s: s.__setitem__("default_session_id", "proj-s"))
    kwargs = await _main_prompt_kwargs(env, monkeypatch)
    assert kwargs["session_id"] is None


async def test_reset_context_in_main_channel_clears_only_the_main_session(env):
    update_project_state(env.bot_dir, lambda s: s.update(
        {"default_session_id": "proj-s", "main_channel_session_id": "main-s"}))
    channel_id = env.bot.project_manager.channel_id
    inter = _interaction(channel_id)

    await env.cog.reset_context.callback(env.cog, inter)
    await env.prompt_cog._workers[channel_id]

    state = load_project_state(env.bot_dir)
    assert state.get("main_channel_session_id") is None
    assert state["default_session_id"] == "proj-s"
    assert "Context reset" in inter.channel.send.call_args.args[0]


async def test_reset_context_in_some_other_channel_is_refused(env):
    inter = _interaction(555)
    await env.cog.reset_context.callback(env.cog, inter)
    assert inter.response.send_message.call_args.kwargs.get("ephemeral") is True
