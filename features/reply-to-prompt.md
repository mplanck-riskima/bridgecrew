# reply-to-prompt

**Started:** 2026-12-24  
**Completed:** 2026-12-25  
**Cost:** $0.4150

## Summary

## reply-to-prompt

If you forget to @mention the bot, you can now reply to the earlier message with an @mention and the bot reads the replied-to message as part of the prompt.

### Behavior
- Works in project threads and the main channel.
- A bare `@bot` reply makes the original message the prompt.
- A reply with text produces `[Replying to <name>'s message]:\n<original>\n\n<your text>`.
- Attachments on the original are downloaded like attachments on the reply, and a voice note on the original is transcribed (a voice note on the reply takes priority).
- A .txt-only bare reply still counts as the prompt.
- If the original is deleted or can't be fetched, the bot falls back to the reply text alone.
- Replying to one of the bot's own messages also works, and now carries that message as context.
- The captains-only role gate and queueing are unchanged.

### Key files
- `discord_cogs/claude_prompt.py`: new `_fetch_replied_message` helper (uses `message.reference.resolved`, falling back to `channel.fetch_message`), and `on_message` merges the replied message's text, attachments and voice note before the empty-prompt check.
- `tests/bot/test_reply_to_prompt.py`: 4 tests (bare reply, reply with text, voice/attachments, unfetchable original). The full bot suite of 331 tests passes.

### Decisions
- Small change, so no design doc or plan was written.
- Only real `discord.MessageReference` values are honored, which keeps existing MagicMock-based tests unaffected.
- Not manually tested in Discord. The bot needs a restart to pick up the change.
