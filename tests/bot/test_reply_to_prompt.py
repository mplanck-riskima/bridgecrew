"""Replying to a message with an @mention pulls the replied-to message into the prompt."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from discord_cogs import claude_prompt as cp


def _replied(content="deploy the thing", voice=False, attachments=None):
    r = MagicMock(spec=discord.Message)
    r.content = content
    r.author.display_name = "Max"
    r.attachments = attachments or []
    r.flags.voice = voice
    return r


def _cog_and_message(content: str, replied):
    bot = MagicMock()
    bot.user.id = 1
    bot._restart_requested = False
    bot.project_manager.channel_id = 5

    cog = cp.ClaudePromptCog(bot)
    cog._worker = AsyncMock()

    msg = MagicMock()
    msg.mentions = [bot.user]
    msg.content = content
    msg.flags.voice = False
    msg.attachments = []
    msg.channel = MagicMock(spec=discord.TextChannel)
    msg.channel.id = 5
    msg.channel.send = AsyncMock()
    msg.add_reaction = AsyncMock()
    ref = MagicMock(spec=discord.MessageReference)
    ref.resolved = replied
    ref.message_id = 99
    msg.reference = ref
    return cog, msg


@pytest.mark.asyncio
async def test_bare_mention_reply_uses_original_as_prompt(monkeypatch):
    monkeypatch.setattr(cp, "has_captain_role", lambda _a: True)
    cog, msg = _cog_and_message("<@1>", _replied("deploy the thing"))

    await cog.on_message(msg)

    assert cog._queues[5].get_nowait().prompt == "deploy the thing"
    msg.channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_reply_with_text_quotes_original(monkeypatch):
    monkeypatch.setattr(cp, "has_captain_role", lambda _a: True)
    cog, msg = _cog_and_message("<@1> please do this", _replied("deploy the thing"))

    await cog.on_message(msg)

    prompt = cog._queues[5].get_nowait().prompt
    assert prompt == '[REPLYING] "deploy the thing"\n\nplease do this'


@pytest.mark.asyncio
async def test_reply_snippet_is_truncated_to_a_few_words(monkeypatch):
    monkeypatch.setattr(cp, "has_captain_role", lambda _a: True)
    cog, msg = _cog_and_message(
        "<@1> please do this", _replied("one two three four five six seven eight nine ten")
    )

    await cog.on_message(msg)

    prompt = cog._queues[5].get_nowait().prompt
    assert prompt == '[REPLYING] "one two three four five six seven eight..."\n\nplease do this'


@pytest.mark.asyncio
async def test_reply_inherits_voice_and_attachments(monkeypatch):
    monkeypatch.setattr(cp, "has_captain_role", lambda _a: True)
    voice = MagicMock()
    voice.filename = "voice-message.ogg"
    cog, msg = _cog_and_message("<@1>", _replied("", voice=True, attachments=[voice]))

    await cog.on_message(msg)

    queued = cog._queues[5].get_nowait()
    assert queued.voice_attachment is voice
    assert queued.attachments == []


@pytest.mark.asyncio
async def test_unfetchable_original_falls_back_to_reply_text(monkeypatch):
    monkeypatch.setattr(cp, "has_captain_role", lambda _a: True)
    cog, msg = _cog_and_message("<@1> hello", None)
    msg.channel.fetch_message = AsyncMock(
        side_effect=discord.NotFound(MagicMock(status=404, reason="x"), "gone")
    )

    await cog.on_message(msg)

    assert cog._queues[5].get_nowait().prompt == "hello"
