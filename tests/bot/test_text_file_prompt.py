"""A bare mention with a .txt attached uses the file as the prompt."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from discord_cogs import claude_prompt as cp


def _cog_and_message(filename: str):
    bot = MagicMock()
    bot.user.id = 1
    bot._restart_requested = False
    bot.project_manager.channel_id = 5

    cog = cp.ClaudePromptCog(bot)
    cog._worker = AsyncMock()

    msg = MagicMock()
    msg.mentions = [bot.user]
    msg.content = "<@1>"
    msg.flags.voice = False
    attachment = MagicMock()
    attachment.filename = filename
    msg.attachments = [attachment]
    msg.channel = MagicMock(spec=discord.TextChannel)
    msg.channel.id = 5
    msg.channel.send = AsyncMock()
    return cog, msg, attachment


@pytest.mark.asyncio
async def test_bare_mention_with_text_file_queues_it_as_the_prompt(monkeypatch):
    monkeypatch.setattr(cp, "has_captain_role", lambda _author: True)
    cog, msg, attachment = _cog_and_message("message.txt")

    await cog.on_message(msg)

    queued = cog._queues[5].get_nowait()
    assert "treat its contents as my prompt" in queued.prompt
    assert queued.attachments == [attachment]
    msg.channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_bare_mention_with_other_file_still_asks_for_a_prompt(monkeypatch):
    monkeypatch.setattr(cp, "has_captain_role", lambda _author: True)
    cog, msg, _ = _cog_and_message("screenshot.png")

    await cog.on_message(msg)

    msg.channel.send.assert_awaited_once_with("Send a prompt after mentioning me.")
    assert cog._queues == {}
