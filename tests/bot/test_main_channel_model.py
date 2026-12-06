"""/model in the main channel: its own saved model, separate from the bridgecrew project."""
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
    # Keep the tests away from the real bot repo's state file
    monkeypatch.setattr(cp, "BOT_DIR", bot_dir, raising=False)
    monkeypatch.setattr(status_mod, "BOT_DIR", bot_dir, raising=False)
    prompt_cog = cp.ClaudePromptCog(bot)
    bot.cogs = {"ClaudePromptCog": prompt_cog}
    return type("E", (), dict(bot=bot, project=project, bot_dir=bot_dir,
                              prompt_cog=prompt_cog, cog=StatusCog(bot)))


def _interaction(channel_id):
    inter = MagicMock()
    inter.channel = MagicMock(spec=discord.TextChannel)
    inter.channel.id = channel_id
    inter.response = AsyncMock()
    return inter


async def test_model_in_main_channel_leaves_project_model_alone(env):
    update_project_state(env.bot_dir, lambda s: s.__setitem__("preferred_model", "proj-m"))
    inter = _interaction(env.bot.project_manager.channel_id)

    await env.cog.set_model.callback(env.cog, inter, "claude-haiku-5-5")

    state = load_project_state(env.bot_dir)
    assert state["main_channel_model"] == "claude-haiku-5-5"
    assert state["preferred_model"] == "proj-m"
    assert "main channel" in inter.response.send_message.call_args.args[0]


async def test_model_in_other_channel_is_refused(env):
    inter = _interaction(555)

    await env.cog.set_model.callback(env.cog, inter, "claude-haiku-5-5")

    assert "main_channel_model" not in load_project_state(env.bot_dir)
    assert inter.response.send_message.call_args.kwargs.get("ephemeral") is True


class _Captured(Exception):
    pass


async def _model_used_in_main_channel(env, monkeypatch):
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
    return seen["model"]


async def test_main_channel_prompt_uses_main_channel_model(env, monkeypatch):
    update_project_state(env.bot_dir, lambda s: s.update(
        {"preferred_model": "proj-m", "main_channel_model": "main-m"}))
    assert await _model_used_in_main_channel(env, monkeypatch) == "main-m"


async def test_main_channel_prompt_falls_back_to_project_model(env, monkeypatch):
    update_project_state(env.bot_dir, lambda s: s.__setitem__("preferred_model", "proj-m"))
    assert await _model_used_in_main_channel(env, monkeypatch) == "proj-m"
