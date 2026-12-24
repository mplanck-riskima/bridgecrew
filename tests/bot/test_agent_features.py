"""Task 7: feature operations run in an agent's scope inside agent threads."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import core.mcp_client as mcp_client
import core.usage_tracker as usage_tracker
import discord_cogs.claude_prompt as cp
import discord_cogs.features as fc
from core.agents import holder_of_feature, save_agent
from core.state import load_project_state, update_project_state
from models.agent import Agent
from models.session import StreamEvent

AGENT_A = 6001
AGENT_B = 6002


class FakeStreamer:
    def __init__(self, channel, on_cancel=None):
        self._finalized = False
        self.current_text = ""
        self.all_messages = []

    async def start(self, **kwargs):
        pass

    async def feed(self, text):
        self.current_text += text

    async def tick(self):
        pass

    async def finalize(self):
        self._finalized = True

    async def send_cancelled(self):
        self._finalized = True

    async def send_error(self, text):
        self._finalized = True


@pytest.fixture
def env(fake_bot, monkeypatch):
    bot, project, tmp_path = fake_bot
    project_dir = tmp_path / project.name
    bot.workspace_dir = tmp_path
    bot.notify_worker_done = AsyncMock()

    monkeypatch.setattr(cp, "DiscordStreamer", FakeStreamer)
    monkeypatch.setattr(cp, "has_captain_role", lambda m: True)

    def _no_usage():
        raise RuntimeError("no usage in tests")
    monkeypatch.setattr(usage_tracker, "get_usage_summary", _no_usage)

    mcp = SimpleNamespace(
        get_features=AsyncMock(return_value=[]),
        get_session_feature=AsyncMock(return_value=None),
        start_feature_session=AsyncMock(return_value=True),
        resume_feature_session=AsyncMock(return_value=True),
        complete_feature=AsyncMock(return_value=True),
        post_cost=AsyncMock(),
        register_feature_session=AsyncMock(return_value={"ok": True}),
        abandon_feature_sessions=AsyncMock(return_value=1),
    )
    for name, fn in vars(mcp).items():
        monkeypatch.setattr(mcp_client, name, fn)

    import core.bridgecrew_client as bc
    monkeypatch.setattr(bc, "report_feature_started", MagicMock(return_value=None))
    monkeypatch.setattr(bc, "report_feature_completed", MagicMock(return_value=None))

    prompt_cog = cp.ClaudePromptCog(bot)
    features_cog = fc.FeaturesCog(bot)
    bot.cogs["ClaudePromptCog"] = prompt_cog
    bot.cogs["FeaturesCog"] = features_cog
    bot.get_cog = lambda name: bot.cogs.get(name)
    bot.claude_runner.events = lambda kw: [
        StreamEvent(type="text", content="ok"),
        StreamEvent(type="result", session_id=f"s-run-{kw['thread_id']}", cost_usd=0.1,
                    input_tokens=100, output_tokens=5, model="claude-test"),
    ]
    return SimpleNamespace(bot=bot, project=project, project_dir=project_dir, tmp_path=tmp_path,
                           prompt_cog=prompt_cog, features_cog=features_cog, mcp=mcp)


def _make_agent(e, thread_id, name, session="s-old"):
    cwd = e.tmp_path / f"wt-{name}"
    cwd.mkdir()
    agent = Agent(thread_id=thread_id, project=e.project.name, name=name,
                  feature_name=f"feat-{name}", cwd=str(cwd), session_id=session)
    save_agent(e.project_dir, agent)
    e.bot.project_manager.register_agent(agent)

    def _seed(s):
        s["default_session_id"] = session
        s["active_feature_name"] = f"feat-{name}"
    update_project_state(e.project_dir, _seed, agent_id=thread_id)
    return agent


def _write_feature(project_dir: Path, name: str, status="active", sessions=None):
    d = project_dir / ".claude" / "features"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name.replace('-', '_')}.json").write_text(json.dumps({
        "name": name, "status": status, "sessions": sessions or [],
    }), encoding="utf-8")


def _thread(thread_id):
    ch = MagicMock(spec=discord.Thread)
    ch.id = thread_id
    ch.send = AsyncMock()
    return ch


def _interaction(thread_id):
    inter = MagicMock()
    inter.channel = _thread(thread_id)
    inter.channel_id = thread_id
    inter.response = AsyncMock()
    inter.edit_original_response = AsyncMock()
    return inter


async def _drain(cog, timeout=3.0):
    for _ in range(3):
        workers = [w for w in cog._workers.values() if not w.done()]
        if not workers:
            await asyncio.sleep(0)
            continue
        _, pending = await asyncio.wait(workers, timeout=timeout)
        for w in pending:
            w.cancel()
        assert not pending, "worker did not finish (blocked?)"
        await asyncio.sleep(0)


def _sent_text(mock) -> str:
    parts = []
    for call in mock.await_args_list:
        parts.extend(str(a) for a in call.args)
        parts.extend(str(v) for v in call.kwargs.values())
    return "\n".join(parts)


# ── /start-feature in an agent thread ────────────────────────────────────────

async def test_start_feature_in_agent_thread_updates_agent_file_only(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    agent = _make_agent(env, AGENT_A, "a")
    inter = _interaction(AGENT_A)

    await env.features_cog.start_feature.callback(env.features_cog, inter, "feat-new")
    await _drain(env.prompt_cog)

    # Claude ran in the agent's cwd, in the agent's thread
    call = env.bot.claude_runner.calls[-1]
    assert Path(call["project_dir"]) == Path(agent.cwd)
    assert call["thread_id"] == AGENT_A
    assert f"project_dir='{env.project_dir}'" in call["workspace_context"]
    # feature-mcp registration uses the MAIN project dir
    env.mcp.register_feature_session.assert_awaited_with(
        env.project_dir, f"s-run-{AGENT_A}", "feat-new", "start",
        keep_active_sessions=["s-parent"])
    env.mcp.start_feature_session.assert_not_awaited()

    agent_state = load_project_state(env.project_dir, AGENT_A)
    assert agent_state["active_feature_name"] == "feat-new"
    assert agent_state["default_session_id"] == f"s-run-{AGENT_A}"
    assert "pending_feature_op" not in agent_state
    # Agent record kept in sync (feature binding + session id)
    assert agent_state["agent"]["feature_name"] == "feat-new"
    assert agent_state["agent"]["session_id"] == f"s-run-{AGENT_A}"
    assert env.bot.project_manager.get_agent_by_thread(AGENT_A).feature_name == "feat-new"

    project_state = load_project_state(env.project_dir)
    assert project_state["default_session_id"] == "s-parent"
    assert project_state["active_feature_name"] == "feat-p"


async def test_project_thread_feature_init_unchanged(env):
    await env.prompt_cog._feature_init_impl(
        _thread(env.project.thread_id), env.project_dir, "feat-p", "start")

    call = env.bot.claude_runner.calls[-1]
    assert Path(call["project_dir"]) == env.project_dir
    assert "Agent context" not in call["workspace_context"]
    state = load_project_state(env.project_dir)
    assert state["active_feature_name"] == "feat-p"
    assert state["default_session_id"] == f"s-run-{env.project.thread_id}"
    assert not (env.project_dir / ".claude-bot" / "agents").exists()
    # Project threads keep the original (result-ignoring) registration call
    env.mcp.start_feature_session.assert_awaited_with(
        env.project_dir, f"s-run-{env.project.thread_id}", "feat-p")
    env.mcp.register_feature_session.assert_not_awaited()


async def test_project_thread_ignores_mcp_conflict_as_before(env):
    env.mcp.start_feature_session.return_value = False  # e.g. a conflict
    await env.prompt_cog._feature_init_impl(
        _thread(env.project.thread_id), env.project_dir, "feat-p", "start")
    assert load_project_state(env.project_dir)["active_feature_name"] == "feat-p"


# ── Refusal when another live session holds the feature ──────────────────────

async def test_agent_feature_change_refused_when_held_by_other_session(env):
    _make_agent(env, AGENT_A, "a")
    _make_agent(env, AGENT_B, "b")
    _write_feature(env.project_dir, "feat-b")
    inter = _interaction(AGENT_A)

    await env.features_cog.resume_feature.callback(env.features_cog, inter, "feat-b")
    await _drain(env.prompt_cog)

    msg = _sent_text(inter.response.send_message)
    assert "agent b" in msg
    assert env.bot.claude_runner.calls == []
    env.mcp.resume_feature_session.assert_not_awaited()
    agent_state = load_project_state(env.project_dir, AGENT_A)
    assert agent_state["active_feature_name"] == "feat-a"
    assert agent_state["agent"]["feature_name"] == "feat-a"


async def test_start_feature_refused_when_project_thread_holds_it(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    _make_agent(env, AGENT_A, "a")
    inter = _interaction(AGENT_A)

    await env.features_cog.start_feature.callback(env.features_cog, inter, "feat-p")
    await _drain(env.prompt_cog)

    assert "the project thread" in _sent_text(inter.response.send_message)
    assert env.bot.claude_runner.calls == []


async def test_queued_feature_init_refused_at_run_time(env):
    """The impl re-checks: the holder may have appeared while the op was queued."""
    agent = _make_agent(env, AGENT_A, "a")
    _make_agent(env, AGENT_B, "b")
    channel = _thread(AGENT_A)

    await env.prompt_cog._feature_init_impl(channel, env.project_dir, "feat-b", "resume", agent=agent)

    assert env.bot.claude_runner.calls == []
    assert "agent b" in _sent_text(channel.send)
    assert load_project_state(env.project_dir, AGENT_A)["active_feature_name"] == "feat-a"


async def test_agent_resuming_its_own_feature_is_allowed(env):
    agent = _make_agent(env, AGENT_A, "a")
    await env.prompt_cog._feature_init_impl(
        _thread(AGENT_A), env.project_dir, "feat-a", "resume", agent=agent)
    assert len(env.bot.claude_runner.calls) == 1


async def test_feature_gate_in_agent_thread_refuses_held_feature(env, monkeypatch):
    agent = _make_agent(env, AGENT_A, "a")
    _make_agent(env, AGENT_B, "b")
    # Agent A has lost its feature binding, so the gate fires
    update_project_state(env.project_dir, lambda s: (s.pop("active_feature_name"), s.pop("default_session_id")),
                         agent_id=AGENT_A)

    class _Gate:
        def __init__(self, features, project_dir, bot, agent_id=None):
            self.select = SimpleNamespace(event=asyncio.Event(),
                                          selected_feature=cp._PendingFeature(name="feat-b"))
            self.select.event.set()
            update_project_state(project_dir, lambda s: s.update({
                "active_feature_name": "feat-b",
                "pending_feature_op": {"action": "resume", "name": "feat-b"}}), agent_id=agent_id)
    monkeypatch.setattr(cp, "FeatureGateView", _Gate)

    channel = _thread(AGENT_A)
    msg = MagicMock()
    msg.channel = channel
    msg.guild = None
    msg.id = 1
    item = cp.QueuedPrompt(message=msg, prompt="hi", project=env.project, agent=agent)
    await env.prompt_cog._process_prompt(item)

    assert env.bot.claude_runner.calls == []
    assert "agent b" in _sent_text(channel.send)
    agent_state = load_project_state(env.project_dir, AGENT_A)
    assert "active_feature_name" not in agent_state
    assert "pending_feature_op" not in agent_state


async def test_project_thread_without_feature_falls_back_to_bugs_and_fixes(env, monkeypatch):
    """No active feature and no dashboard default: use "Bugs & Fixes" instead of the picker."""
    update_project_state(env.project_dir, lambda s: (s.pop("active_feature_name", None),
                                                     s.pop("default_session_id", None)))

    class _Gate:
        def __init__(self, *a, **kw):
            raise AssertionError("feature picker must not be shown")
    monkeypatch.setattr(cp, "FeatureGateView", _Gate)

    channel = _thread(env.project.thread_id)
    msg = MagicMock()
    msg.channel = channel
    msg.guild = None
    msg.id = 2
    item = cp.QueuedPrompt(message=msg, prompt="hi", project=env.project)
    await env.prompt_cog._process_prompt(item)

    assert "Bugs & Fixes" in _sent_text(channel.send)
    assert load_project_state(env.project_dir)["active_feature_name"] == cp.FALLBACK_FEATURE_NAME
    assert len(env.bot.claude_runner.calls) == 1


# ── Completing in an agent thread closes the agent ───────────────────────────

async def test_complete_feature_in_agent_thread_triggers_close_agent(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    agent = _make_agent(env, AGENT_A, "a")
    env.mcp.get_session_feature.side_effect = lambda pdir, sid, **kw: {"name": "feat-a"} if sid == "s-old" else None
    agent_cog = SimpleNamespace(close_agent=AsyncMock())
    env.bot.cogs["AgentCog"] = agent_cog
    inter = _interaction(AGENT_A)

    await env.features_cog.complete_feature.callback(env.features_cog, inter, None)
    await _drain(env.prompt_cog)

    env.mcp.get_session_feature.assert_awaited_with(env.project_dir, "s-old", fallback=False)
    call = env.bot.claude_runner.calls[-1]
    assert Path(call["project_dir"]) == Path(agent.cwd)
    assert call["session_id"] == "s-old"
    env.mcp.complete_feature.assert_awaited_with(env.project_dir, f"s-run-{AGENT_A}")
    agent_cog.close_agent.assert_awaited_once()
    assert agent_cog.close_agent.await_args.args[0].thread_id == AGENT_A

    assert "active_feature_name" not in load_project_state(env.project_dir, AGENT_A)
    project_state = load_project_state(env.project_dir)
    assert project_state["active_feature_name"] == "feat-p"
    assert project_state["default_session_id"] == "s-parent"


async def test_complete_feature_without_agent_cog_is_harmless(env):
    agent = _make_agent(env, AGENT_A, "a")
    channel = _thread(AGENT_A)
    await env.prompt_cog._feature_complete_impl(channel, env.project_dir, "feat-a", "s-old", agent=agent)
    await asyncio.sleep(0)
    env.mcp.complete_feature.assert_awaited()
    assert not env.prompt_cog._agent_close_tasks


async def test_complete_feature_in_project_thread_does_not_close_agents(env):
    _make_agent(env, AGENT_A, "a")
    agent_cog = SimpleNamespace(close_agent=AsyncMock())
    env.bot.cogs["AgentCog"] = agent_cog
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))

    await env.prompt_cog._feature_complete_impl(
        _thread(env.project.thread_id), env.project_dir, "feat-p", "s-parent")
    await asyncio.sleep(0)

    agent_cog.close_agent.assert_not_awaited()
    assert "active_feature_name" not in load_project_state(env.project_dir)


# ── Reset context in agent scope ─────────────────────────────────────────────

async def test_reset_context_in_agent_thread_clears_agent_session_only(env):
    update_project_state(env.project_dir, lambda s: s.__setitem__("default_session_id", "s-parent"))
    agent = _make_agent(env, AGENT_A, "a")
    channel = _thread(AGENT_A)

    await env.prompt_cog._reset_context_impl(channel, env.project_dir, "", "s-old", agent=agent)

    agent_state = load_project_state(env.project_dir, AGENT_A)
    assert agent_state["default_session_id"] is None
    assert agent_state["agent"]["session_id"] == ""
    assert load_project_state(env.project_dir)["default_session_id"] == "s-parent"


async def test_enqueue_resolves_agent_from_thread(env):
    """Callers that don't pass an agent (e.g. /reset-context) still get agent scope."""
    update_project_state(env.project_dir, lambda s: s.__setitem__("default_session_id", "s-parent"))
    _make_agent(env, AGENT_A, "a")

    await env.prompt_cog.enqueue_reset_context(_thread(AGENT_A), env.project_dir, "", "s-old")
    await _drain(env.prompt_cog)

    assert load_project_state(env.project_dir, AGENT_A)["default_session_id"] is None
    assert load_project_state(env.project_dir)["default_session_id"] == "s-parent"


# ── Holder detection and /list-features ──────────────────────────────────────

async def test_holder_of_feature(env):
    _make_agent(env, AGENT_A, "a", session="s-a")
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    env.mcp.get_features.return_value = [
        {"name": "feat-x", "sessions": [{"session_id": "s-a", "status": "active"}]},
        {"name": "feat-y", "sessions": [{"session_id": "s-parent", "status": "active"}]},
        {"name": "feat-z", "sessions": [{"session_id": "s-cli", "status": "active"}]},
        {"name": "feat-done", "sessions": [{"session_id": "s-a", "status": "completed"}]},
    ]

    assert await holder_of_feature(env.project_dir, "feat-a") == "agent a"
    assert await holder_of_feature(env.project_dir, "feat-p") == "the project thread"
    assert await holder_of_feature(env.project_dir, "feat-x") == "agent a"
    assert await holder_of_feature(env.project_dir, "feat-y") == "the project thread"
    assert await holder_of_feature(env.project_dir, "feat-z") is None
    assert await holder_of_feature(env.project_dir, "feat-done") is None
    assert await holder_of_feature(env.project_dir, "feat-a", exclude_agent_id=AGENT_A) is None


async def test_closed_agent_does_not_hold_feature(env):
    agent = _make_agent(env, AGENT_A, "a")
    agent.status = "closed"
    save_agent(env.project_dir, agent)
    assert await holder_of_feature(env.project_dir, "feat-a") is None


async def test_list_features_shows_holder(env):
    _make_agent(env, AGENT_A, "a")
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    for name in ("feat-a", "feat-p", "feat-free"):
        _write_feature(env.project_dir, name)
    inter = _interaction(env.project.thread_id)

    await env.features_cog.list_features.callback(env.features_cog, inter)

    text = _sent_text(inter.response.send_message)
    lines = {ln.split("`")[1]: ln for ln in text.splitlines() if ln.startswith("- `")}
    assert "agent a" in lines["feat-a"]
    assert "the project thread" in lines["feat-p"]
    assert "held by" not in lines["feat-free"]


async def test_list_features_without_agents_is_unchanged(env):
    update_project_state(env.project_dir, lambda s: s.__setitem__("active_feature_name", "feat-p"))
    _write_feature(env.project_dir, "feat-p")
    inter = _interaction(env.project.thread_id)

    await env.features_cog.list_features.callback(env.features_cog, inter)

    assert "held by" not in _sent_text(inter.response.send_message)


async def test_resolve_project_returns_agent(env):
    agent = _make_agent(env, AGENT_A, "a")
    project, project_dir, got = env.features_cog._resolve_project(_interaction(AGENT_A))
    assert project is env.project and project_dir == env.project_dir and got is agent
    project, project_dir, got = env.features_cog._resolve_project(_interaction(env.project.thread_id))
    assert project is env.project and got is None


# ── feature-mcp conflict (holder is not a bot session) ───────────────────────

@pytest.mark.parametrize("action", ["start", "resume"])
async def test_agent_feature_init_refused_on_mcp_conflict(env, action):
    agent = _make_agent(env, AGENT_A, "a")
    env.mcp.register_feature_session.return_value = {
        "ok": False, "conflict": True, "conflicting_session_id": "cli-session-1234"}
    channel = _thread(AGENT_A)

    await env.prompt_cog._feature_init_impl(channel, env.project_dir, "feat-cli", action, agent=agent)

    env.mcp.register_feature_session.assert_awaited_with(
        env.project_dir, f"s-run-{AGENT_A}", "feat-cli", action)
    msg = _sent_text(channel.send)
    assert "feat-cli" in msg and "another session" in msg and "cli-sess" in msg
    agent_state = load_project_state(env.project_dir, AGENT_A)
    assert agent_state["active_feature_name"] == "feat-a"
    assert agent_state["agent"]["feature_name"] == "feat-a"
    # The run's new session is rolled back to the agent's previous one
    assert agent_state["default_session_id"] == "s-old"
    assert agent_state["agent"]["session_id"] == "s-old"
    assert env.bot.project_manager.get_agent_by_thread(AGENT_A).feature_name == "feat-a"
    assert env.bot.project_manager.get_agent_by_thread(AGENT_A).session_id == "s-old"


async def test_agent_feature_init_refused_on_mcp_error(env):
    agent = _make_agent(env, AGENT_A, "a")
    env.mcp.register_feature_session.return_value = {"ok": False, "error": "feature-mcp unreachable"}
    channel = _thread(AGENT_A)

    await env.prompt_cog._feature_init_impl(channel, env.project_dir, "feat-new", "start", agent=agent)

    assert "unreachable" in _sent_text(channel.send)
    assert load_project_state(env.project_dir, AGENT_A)["active_feature_name"] == "feat-a"


# ── /reset-context command scope ─────────────────────────────────────────────

def _seed_project_feature(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    _write_feature(env.project_dir, "feat-p")
    # Simulate get_session_feature's "any active feature" fallback returning the project's feature
    env.mcp.get_session_feature.side_effect = lambda pdir, sid, **kw: {"name": "feat-p"}


async def test_reset_context_command_in_agent_thread_uses_agent_scope(env):
    from discord_cogs.status import StatusCog
    _seed_project_feature(env)
    agent = _make_agent(env, AGENT_A, "a")
    status_cog = StatusCog(env.bot)
    inter = _interaction(AGENT_A)

    await status_cog.reset_context.callback(status_cog, inter)
    await _drain(env.prompt_cog)

    calls = env.bot.claude_runner.calls
    assert calls and all(c["thread_id"] == AGENT_A for c in calls)
    assert all(Path(c["project_dir"]) == Path(agent.cwd) for c in calls)
    assert calls[0]["session_id"] == "s-old"  # the agent's session, not s-parent
    assert "feat-a" in calls[0]["prompt"] and "feat-p" not in calls[0]["prompt"]
    env.mcp.abandon_feature_sessions.assert_awaited_once_with(env.project_dir, "feat-a")
    env.mcp.register_feature_session.assert_awaited_with(
        env.project_dir, f"s-run-{AGENT_A}", "feat-a", "resume",
        keep_active_sessions=["s-parent"])
    env.mcp.resume_feature_session.assert_not_awaited()
    project_state = load_project_state(env.project_dir)
    assert project_state["default_session_id"] == "s-parent"
    assert project_state["active_feature_name"] == "feat-p"
    assert load_project_state(env.project_dir, AGENT_A)["default_session_id"] == f"s-run-{AGENT_A}"


async def test_reset_context_command_in_project_thread_unchanged(env):
    from discord_cogs.status import StatusCog
    _seed_project_feature(env)
    _make_agent(env, AGENT_A, "a")
    status_cog = StatusCog(env.bot)
    inter = _interaction(env.project.thread_id)

    await status_cog.reset_context.callback(status_cog, inter)
    await _drain(env.prompt_cog)

    calls = env.bot.claude_runner.calls
    assert calls[0]["session_id"] == "s-parent"
    assert all(Path(c["project_dir"]) == env.project_dir for c in calls)
    env.mcp.abandon_feature_sessions.assert_awaited_once_with(env.project_dir, "feat-p")
    env.mcp.resume_feature_session.assert_awaited_with(
        env.project_dir, f"s-run-{env.project.thread_id}", "feat-p",
        keep_active_sessions=["s-old"])  # the agent's live session is kept
    env.mcp.register_feature_session.assert_not_awaited()
    assert load_project_state(env.project_dir, AGENT_A)["default_session_id"] == "s-old"


# ── mcp_client.register_feature_session parses feature-mcp replies ───────────

class _FakeResp:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


def _fake_httpx(monkeypatch, resp):
    import httpx
    posted = []

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            posted.append((url, json))
            return resp
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    return posted


@pytest.mark.parametrize("body,expected", [
    ({"status": "started", "feature_name": "f"}, {"ok": True}),
    ({"status": "resumed", "feature_name": "f"}, {"ok": True}),
    ({"status": "conflict", "conflicting_session_id": "cli-1", "warning": "w"},
     {"ok": False, "conflict": True, "conflicting_session_id": "cli-1"}),
    ({"error": "Feature 'f' not found"}, {"ok": False, "error": "Feature 'f' not found"}),
])
async def test_register_feature_session_parses_reply(monkeypatch, tmp_path, body, expected):
    posted = _fake_httpx(monkeypatch, _FakeResp(200, body))
    assert await mcp_client.register_feature_session(tmp_path, "sid", "f", "start") == expected
    assert posted[0][1] == {"session_id": "sid", "force": False}


async def test_register_feature_session_http_error_and_resume_payload(monkeypatch, tmp_path):
    posted = _fake_httpx(monkeypatch, _FakeResp(500, {}))
    result = await mcp_client.register_feature_session(tmp_path, "sid", "f", "resume")
    assert result["ok"] is False and "500" in result["error"]
    assert "/sessions/sid/resume" in posted[0][0]
    assert posted[0][1] == {"feature_name": "f", "force": False}


# ── C1: keep_active_sessions opt-in (other bot scopes' live sessions) ────────

async def test_agent_registration_keeps_other_scopes_sessions_not_its_own(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    agent = _make_agent(env, AGENT_A, "a", session="s-a-old")
    _make_agent(env, AGENT_B, "b", session="s-b")

    await env.prompt_cog._feature_init_impl(
        _thread(AGENT_A), env.project_dir, "feat-new", "start", agent=agent)

    call = env.mcp.register_feature_session.await_args
    keep = call.kwargs["keep_active_sessions"]
    assert sorted(keep) == ["s-b", "s-parent"]
    assert "s-a-old" not in keep and f"s-run-{AGENT_A}" not in keep


async def test_project_thread_registration_keeps_agent_sessions_only(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    _make_agent(env, AGENT_A, "a", session="s-a")

    await env.prompt_cog._feature_init_impl(
        _thread(env.project.thread_id), env.project_dir, "feat-q", "start")

    env.mcp.start_feature_session.assert_awaited_with(
        env.project_dir, f"s-run-{env.project.thread_id}", "feat-q",
        keep_active_sessions=["s-a"])


async def test_closed_agents_sessions_are_not_kept(env):
    from core.agents import other_scope_sessions
    update_project_state(env.project_dir, lambda s: s.__setitem__("default_session_id", "s-parent"))
    agent = _make_agent(env, AGENT_A, "a", session="s-a")
    _make_agent(env, AGENT_B, "b", session="s-b")
    agent.status = "closed"
    save_agent(env.project_dir, agent)
    assert other_scope_sessions(env.project_dir, None) == ["s-b"]
    assert other_scope_sessions(env.project_dir, AGENT_B) == ["s-parent"]


@pytest.mark.parametrize("action,key", [("start", "session_id"), ("resume", "feature_name")])
async def test_mcp_client_sends_keep_list_only_when_given(monkeypatch, tmp_path, action, key):
    posted = _fake_httpx(monkeypatch, _FakeResp(200, {"status": "started"}))
    await mcp_client.register_feature_session(tmp_path, "sid", "f", action,
                                              keep_active_sessions=["s-x"])
    assert posted[0][1]["keep_active_sessions"] == ["s-x"]
    fn = mcp_client.start_feature_session if action == "start" else mcp_client.resume_feature_session
    await fn(tmp_path, "sid", "f", keep_active_sessions=["s-y"])
    assert posted[1][1]["keep_active_sessions"] == ["s-y"]
    await fn(tmp_path, "sid", "f")
    assert "keep_active_sessions" not in posted[2][1]


# ── I1: project-thread "any active feature" fallbacks skip agents' features ──

async def test_get_session_feature_fallback_controls(monkeypatch, tmp_path):
    feats = [{"name": "feat-a", "status": "active",
              "sessions": [{"session_id": "s-a", "status": "active"}]}]
    monkeypatch.setattr(mcp_client, "get_features", AsyncMock(return_value=feats))
    assert (await mcp_client.get_session_feature(tmp_path, "unknown"))["name"] == "feat-a"
    assert await mcp_client.get_session_feature(tmp_path, "unknown", fallback=False) is None
    assert await mcp_client.get_session_feature(
        tmp_path, "unknown", exclude_from_fallback={"feat-a"}) is None
    # an exact session match is never affected
    assert (await mcp_client.get_session_feature(tmp_path, "s-a", fallback=False))["name"] == "feat-a"


async def test_reset_context_in_project_thread_never_takes_an_agents_feature(env):
    from discord_cogs.status import StatusCog
    update_project_state(env.project_dir, lambda s: s.__setitem__("default_session_id", "s-parent"))
    _make_agent(env, AGENT_A, "a")
    _write_feature(env.project_dir, "feat-a",
                   sessions=[{"session_id": "s-old", "status": "active"}])

    def _sf(pdir, sid, exclude_from_fallback=(), **kw):
        return None if "feat-a" in exclude_from_fallback else {"name": "feat-a"}
    env.mcp.get_session_feature.side_effect = _sf
    status_cog = StatusCog(env.bot)
    inter = _interaction(env.project.thread_id)

    await status_cog.reset_context.callback(status_cog, inter)
    await _drain(env.prompt_cog)

    env.mcp.abandon_feature_sessions.assert_not_awaited()
    env.mcp.resume_feature_session.assert_not_awaited()
    assert all("feat-a" not in c["prompt"] for c in env.bot.claude_runner.calls)
    assert "project session" in _sent_text(inter.response.send_message)
    agent_state = load_project_state(env.project_dir, AGENT_A)
    assert agent_state["default_session_id"] == "s-old"
    assert agent_state["active_feature_name"] == "feat-a"


async def test_project_prompt_feature_lookup_excludes_agent_features(env):
    update_project_state(env.project_dir, lambda s: s.__setitem__("default_session_id", "s-parent"))
    _make_agent(env, AGENT_A, "a")
    env.mcp.get_session_feature.side_effect = lambda pdir, sid, **kw: {"name": "feat-p"}
    msg = MagicMock()
    msg.channel = _thread(env.project.thread_id)
    msg.guild = None
    msg.id = 1
    item = cp.QueuedPrompt(message=msg, prompt="hi", project=env.project)
    await env.prompt_cog._process_prompt(item)

    call = env.mcp.get_session_feature.await_args
    assert call.args == (env.project_dir, "s-parent")
    assert "feat-a" in call.kwargs["exclude_from_fallback"]


# ── I3: /repair-project doesn't treat agents' concurrent features as corruption ─

async def test_repair_project_ignores_agent_held_active_features(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    _make_agent(env, AGENT_A, "a")
    _make_agent(env, AGENT_B, "b")
    for name in ("feat-p", "feat-a", "feat-b"):
        _write_feature(env.project_dir, name)
    inter = _interaction(env.project.thread_id)

    await env.features_cog.repair_project.callback(env.features_cog, inter)

    text = _sent_text(inter.response.send_message)
    assert "No issues found" in text
    for name in ("feat-p", "feat-a", "feat-b"):
        assert json.loads((env.project_dir / ".claude" / "features" /
                           f"{name.replace('-', '_')}.json").read_text())["status"] == "active"


async def test_repair_project_still_flags_strays_but_never_offers_agent_features(env):
    update_project_state(env.project_dir, lambda s: s.update(
        {"default_session_id": "s-parent", "active_feature_name": "feat-p"}))
    _make_agent(env, AGENT_A, "a")
    for name in ("feat-p", "feat-a", "feat-x"):
        _write_feature(env.project_dir, name)
    inter = _interaction(env.project.thread_id)

    await env.features_cog.repair_project.callback(env.features_cog, inter)

    call = inter.response.send_message.await_args
    text = call.args[0]
    assert "feat-p" in text and "feat-x" in text and "feat-a" not in text
    view = call.kwargs["view"]
    options = [o.value for item in view.children for o in getattr(item, "options", [])]
    assert "feat-a" not in options


# ── I4: a failed spawn-time feature init rolls the new agent back ────────────

def _with_agent_cog(env):
    import discord_cogs.agents as agents_mod
    threads = {env.project.thread_id: _thread(env.project.thread_id), AGENT_A: _thread(AGENT_A)}
    env.bot.get_channel = lambda tid: threads.get(tid)
    agent_cog = agents_mod.AgentCog(env.bot)
    env.bot.cogs["AgentCog"] = agent_cog
    return threads


async def _settle(env):
    await _drain(env.prompt_cog)
    for _ in range(3):
        tasks = list(env.prompt_cog._agent_close_tasks)
        if tasks:
            await asyncio.wait(tasks, timeout=5)
        await asyncio.sleep(0)


async def test_failed_spawn_feature_init_closes_the_new_agent(env):
    threads = _with_agent_cog(env)
    agent = _make_agent(env, AGENT_A, "a")
    env.mcp.register_feature_session.return_value = {"ok": False, "error": "feature-mcp unreachable"}

    await env.prompt_cog.enqueue_feature_init(
        threads[AGENT_A], env.project_dir, "feat-new", "start", agent=agent, spawn=True)
    await _settle(env)

    assert env.bot.project_manager.get_agent_by_thread(AGENT_A) is None
    assert agent.status == "closed"
    assert "closed" in _sent_text(threads[AGENT_A].send)  # close note in the agent thread
    note = _sent_text(threads[env.project.thread_id].send)
    assert "`a`" in note and "feat-new" in note
    env.mcp.abandon_feature_sessions.assert_not_awaited()  # never release someone else's lock


async def test_failed_non_spawn_feature_init_keeps_the_agent(env):
    threads = _with_agent_cog(env)
    agent = _make_agent(env, AGENT_A, "a")
    env.mcp.register_feature_session.return_value = {"ok": False, "error": "feature-mcp unreachable"}

    await env.prompt_cog.enqueue_feature_init(
        threads[AGENT_A], env.project_dir, "feat-new", "start", agent=agent)
    await _settle(env)

    assert env.bot.project_manager.get_agent_by_thread(AGENT_A) is not None


async def test_successful_spawn_feature_init_keeps_the_agent(env):
    threads = _with_agent_cog(env)
    agent = _make_agent(env, AGENT_A, "a")

    await env.prompt_cog.enqueue_feature_init(
        threads[AGENT_A], env.project_dir, "feat-a", "resume", agent=agent, spawn=True)
    await _settle(env)

    assert env.bot.project_manager.get_agent_by_thread(AGENT_A) is not None
