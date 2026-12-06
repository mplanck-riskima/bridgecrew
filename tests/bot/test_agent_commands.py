"""Task 10: /status, /model, /cancel, /reset-context, /clear-work, /list-queue in agent threads."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import discord_cogs.claude_prompt as cp
import discord_cogs.status as status_mod
from core.agents import save_agent
from core.state import load_project_state, update_project_state
from discord_cogs.status import StatusCog
from models.agent import Agent

AGENT_A = 7001
AGENT_B = 7002


def _thread(tid):
    t = MagicMock(spec=discord.Thread)
    t.id = tid
    t.send = AsyncMock()
    return t


def _interaction(tid):
    inter = MagicMock()
    inter.channel = _thread(tid)
    inter.channel_id = tid
    inter.response = AsyncMock()
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock()
    inter.edit_original_response = AsyncMock()
    return inter


@pytest.fixture
def env(fake_bot, monkeypatch):
    bot, project, tmp_path = fake_bot
    project_dir = tmp_path / project.name
    bot.workspace_dir = tmp_path
    prompt_cog = cp.ClaudePromptCog(bot)
    bot.cogs = {"ClaudePromptCog": prompt_cog}
    bot.get_cog = lambda n: bot.cogs.get(n)

    def _no_usage():
        raise RuntimeError("no usage")
    monkeypatch.setattr(status_mod, "get_usage_summary", lambda: _usage())
    monkeypatch.setattr(status_mod, "fmt_time_until", lambda x: "soon")
    monkeypatch.setattr(status_mod, "get_rate_limits", lambda: status_mod.RateLimits())
    monkeypatch.setattr(status_mod, "probe_rate_limits", lambda: __import__("asyncio").sleep(0, False))
    cog = StatusCog(bot)
    return type("E", (), dict(bot=bot, project=project, project_dir=project_dir, tmp_path=tmp_path,
                              prompt_cog=prompt_cog, cog=cog))


def _usage():
    from core.usage_tracker import get_usage_summary
    # build a zeroed summary through the real module's dataclasses if available
    import core.usage_tracker as ut
    w = MagicMock(output_tokens=0, input_tokens=0, cost_usd=0.0, request_count=0)
    return MagicMock(five_hour=w, today=w, seven_day=w, daily_resets_at=None)


def _make_agent(e, tid, name, session="s-agent"):
    cwd = e.tmp_path / f"wt-{name}"
    cwd.mkdir()
    agent = Agent(thread_id=tid, project=e.project.name, name=name, feature_name=f"feat-{name}",
                  cwd=str(cwd), worktree=str(cwd), branch=f"agent/{name}", session_id=session)
    save_agent(e.project_dir, agent)
    e.bot.project_manager.register_agent(agent)
    update_project_state(e.project_dir, lambda s: s.update(
        {"default_session_id": session, "active_feature_name": f"feat-{name}"}), agent_id=tid)
    return agent


def _sent(inter):
    return "\n".join(str(c.args[0]) for c in inter.followup.send.call_args_list)


async def test_status_in_agent_thread_shows_agent_feature_branch_cwd(env, monkeypatch):
    import discord_cogs.status as sm
    monkeypatch.setattr(sm, "fmt_time_until", lambda x: "soon")
    agent = _make_agent(env, AGENT_A, "a", session="abcdefgh-1234")
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "proj-sess-9999", "preferred_model": "project-model"}))
    inter = _interaction(AGENT_A)

    await env.cog.status.callback(env.cog, inter)
    text = _sent(inter)

    assert "feat-a" in text
    assert "agent/a" in text
    assert agent.cwd in text
    assert "abcdefgh" in text and "proj-ses" not in text
    assert "project-model" not in text


async def test_status_in_project_thread_unchanged(env, monkeypatch):
    _make_agent(env, AGENT_A, "a")
    inter = _interaction(env.project.thread_id)
    await env.cog.status.callback(env.cog, inter)
    text = _sent(inter)
    assert "Status for `test-project`" in text
    assert "feat-a" not in text and "agent/a" not in text


async def test_model_in_agent_thread_changes_agent_only(env):
    _make_agent(env, AGENT_A, "a")
    update_project_state(env.project_dir, lambda s: s.__setitem__("preferred_model", "proj-m"))
    inter = _interaction(AGENT_A)

    await env.cog.set_model.callback(env.cog, inter, "claude-opus-5-5")

    assert load_project_state(env.project_dir, AGENT_A)["preferred_model"] == "claude-opus-5-5"
    assert load_project_state(env.project_dir)["preferred_model"] == "proj-m"
    inter.response.send_message.assert_awaited_once()


async def test_model_in_project_thread_unchanged(env):
    _make_agent(env, AGENT_A, "a")
    inter = _interaction(env.project.thread_id)
    await env.cog.set_model.callback(env.cog, inter, "claude-opus-5-5")
    assert load_project_state(env.project_dir)["preferred_model"] == "claude-opus-5-5"
    assert "preferred_model" not in load_project_state(env.project_dir, AGENT_A)


async def test_cancel_in_agent_thread_cancels_only_that_thread(env):
    _make_agent(env, AGENT_A, "a")
    runner = env.bot.claude_runner
    runner._busy.update({AGENT_A, env.project.thread_id})
    inter = _interaction(AGENT_A)

    await env.cog.cancel.callback(env.cog, inter)

    assert AGENT_A not in runner._busy
    assert env.project.thread_id in runner._busy
    assert "Cancelled" in inter.response.send_message.call_args.args[0]


async def test_reset_context_uses_agent_scope(env):
    agent = _make_agent(env, AGENT_A, "a", session="s-agent")
    update_project_state(env.project_dir, lambda s: s.update({"default_session_id": "s-parent"}))
    env.prompt_cog.enqueue_reset_context = AsyncMock(return_value=False)
    inter = _interaction(AGENT_A)

    await env.cog.reset_context.callback(env.cog, inter)

    kw = env.prompt_cog.enqueue_reset_context.call_args.kwargs
    assert kw["old_session_id"] == "s-agent"
    assert kw["feature_name"] == "feat-a"
    assert kw["project_dir"] == env.project_dir
    assert kw["agent"] is agent


async def test_clear_work_and_list_queue_are_thread_keyed(env):
    _make_agent(env, AGENT_A, "a")
    pc = env.prompt_cog
    item_a = MagicMock(cancelled=False)
    item_p = MagicMock(cancelled=False)
    pc._queues[AGENT_A] = asyncio.Queue()
    pc._queues[env.project.thread_id] = asyncio.Queue()
    pc._queues[AGENT_A].put_nowait(item_a)
    pc._queues[env.project.thread_id].put_nowait(item_p)

    inter = _interaction(AGENT_A)
    await pc.clear_work.callback(pc, inter)

    assert item_a.cancelled is True
    assert item_p.cancelled is False
    assert pc._queues[env.project.thread_id].qsize() == 1
    assert "1" in inter.response.send_message.call_args.args[0]

    inter2 = _interaction(AGENT_A)
    await pc.list_queue.callback(pc, inter2)
    assert "Nothing queued" in inter2.response.send_message.call_args.args[0]


async def test_status_in_project_thread_does_not_show_an_agents_feature(env, monkeypatch):
    import json
    import core.mcp_client as mcp_client
    monkeypatch.setattr(mcp_client, "get_features", AsyncMock(return_value=[]))
    _make_agent(env, AGENT_A, "a")
    fdir = env.project_dir / ".claude" / "features"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "feat_a.json").write_text(json.dumps({
        "name": "feat-a", "status": "active",
        "sessions": [{"session_id": "s-agent", "status": "active"}]}), encoding="utf-8")
    inter = _interaction(env.project.thread_id)

    await env.cog.status.callback(env.cog, inter)

    text = _sent(inter)
    assert "feat-a" not in text
    assert "No active feature" in text
