# queue-order

**Started:** 2026-12-25  
**Completed:** 2026-12-25  
**Cost:** $0.5335

## Summary

queue-order: improves queue control and clarity in Discord prompts.

What it does:
- /list-queue now shows an "Earlier #N" button on every queued item except the first. Each press moves that item one slot earlier in the real queue (skipping cancelled entries) and redraws the list with updated numbering.
- Pre-empt "continuation" entries are now prefixed `[CONTINUE] <original prompt>` instead of "continue the work relayed to prompt: ...", making them easy to spot in the queue.
- When @mentioning the bot in a reply, the replied-to message is now summarised as `[REPLYING] "first 8 words..."` followed by the user's text, instead of embedding the full text and author name. A bare mention with no text still uses the full replied-to text as the prompt.

Key files: discord_cogs/claude_prompt.py (QueueListView._build_buttons / _make_move_earlier_button, ClaudePromptCog.move_earlier, _handle_preempt, reply handling in on_message); tests/bot/test_reply_to_prompt.py (updated format test, added truncation test).

Design decisions: QueueListView rebuilds its buttons after each move so numbering stays correct; with 3 buttons per item and Discord's 25-component cap, the view shows at most 8 items (was 12). Removed items lose their button on rebuild but remain struck through in the list text. move_earlier returns False if the worker already dequeued the item. Trade-off: the shorter [CONTINUE] and [REPLYING] formats give the agent less explicit context than the earlier wording. Not verified live in Discord; existing queue and reply tests pass.
