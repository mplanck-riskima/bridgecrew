"""The prompt cog routes agent_* stream events to a live AgentPanel."""
from unittest.mock import AsyncMock, MagicMock

from models.session import StreamEvent
from tests.bot.test_agent_prompt_scope import (  # noqa: F401  (env is a fixture)
    env, _drain, _make_message, AGENT_A, _make_agent,
)


def _channel_with_message_fakes(msg):
    sent = []

    async def _send(content=None, **kw):
        m = MagicMock()
        m.content = content
        m.edit = AsyncMock()
        m.delete = AsyncMock()
        sent.append(m)
        return m

    msg.channel.send = AsyncMock(side_effect=_send)
    return sent


async def test_agent_events_create_and_finalize_panel(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a")
    bot.claude_runner.events = [
        StreamEvent(type="agent_start", content="explore-auth", agent_id="t1",
                    agent_name="explore-auth"),
        StreamEvent(type="agent_progress", agent_id="t1", tool_name="Read", tool_count=1),
        StreamEvent(type="agent_end", content="found it", agent_id="t1",
                    tool_count=4, duration_ms=12000),
        StreamEvent(type="text", content="all done"),
        StreamEvent(type="result", session_id="s-new", cost_usd=0.1,
                    input_tokens=1000, output_tokens=10, model="claude-test"),
    ]
    msg = _make_message(bot, AGENT_A)
    sent = _channel_with_message_fakes(msg)

    await cog.on_message(msg)
    await _drain(cog)

    panels = [m for m in sent if str(m.content).startswith("🧩 Sub-agents")]
    assert len(panels) == 1
    final = panels[0].edit.await_args.kwargs["content"]
    assert "✅ explore-auth · done · 4 tools · 12s" in final


async def test_unfinished_agent_marked_interrupted_when_run_ends(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a")
    bot.claude_runner.events = [
        StreamEvent(type="agent_start", content="orphan", agent_id="t9", agent_name="orphan"),
        StreamEvent(type="result", session_id="s-new", cost_usd=0.1,
                    input_tokens=1000, output_tokens=10, model="claude-test"),
    ]
    msg = _make_message(bot, AGENT_A)
    sent = _channel_with_message_fakes(msg)

    await cog.on_message(msg)
    await _drain(cog)

    panel = [m for m in sent if str(m.content).startswith("🧩")][0]
    assert "❌ orphan · interrupted" in panel.edit.await_args.kwargs["content"]
