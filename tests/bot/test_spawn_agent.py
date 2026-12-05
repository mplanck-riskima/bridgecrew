"""Task 8: /spawn-agent creates a sibling agent thread (optionally a git worktree), with rollback."""
import asyncio
import subprocess
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import core.mcp_client as mcp_client
import discord_cogs.agents as agents_mod
from core import worktree
from core.agents import load_agents
from core.state import load_project_state, state_path, update_project_state
from models.agent import Agent

PROJECT_THREAD = 999


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(path):
    _git(path, "init")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "a.txt").write_text("hi")
    (path / ".gitignore").write_text(".claude-bot/\n.claude/\n")
    _git(path, "add", "a.txt", ".gitignore")
    _git(path, "commit", "-m", "init")


def _thread(thread_id, parent):
    t = MagicMock(spec=discord.Thread)
    t.id = thread_id
    t.parent = parent
    t.mention = f"<#{thread_id}>"
    t.send = AsyncMock()
    t.delete = AsyncMock()
    return t


class FakePromptCog:
    def __init__(self):
        self.enqueue_feature_init = AsyncMock(return_value=False)
        self._queues = {}
        self._workers = {}


@pytest.fixture
def env(fake_bot, monkeypatch):
    bot, project, tmp_path = fake_bot
    project_dir = tmp_path / project.name
    monkeypatch.setattr(mcp_client, "get_features", AsyncMock(return_value=[]))

    parent = MagicMock(spec=discord.TextChannel)
    ids = count(7001)
    created: list = []

    async def _create_thread(**kwargs):
        t = _thread(next(ids), parent)
        t.name = kwargs.get("name")
        t.create_kwargs = kwargs
        created.append(t)
        return t
    parent.create_thread = AsyncMock(side_effect=_create_thread)

    project_thread = _thread(PROJECT_THREAD, parent)
    threads = {PROJECT_THREAD: project_thread}
    bot.get_channel = lambda tid: threads.get(tid) or next((t for t in created if t.id == tid), None)

    prompt_cog = FakePromptCog()
    bot.cogs["ClaudePromptCog"] = prompt_cog
    cog = agents_mod.AgentCog(bot)
    bot.cogs["AgentCog"] = cog
    return SimpleNamespace(bot=bot, project=project, project_dir=project_dir, tmp_path=tmp_path,
                           parent=parent, project_thread=project_thread, created=created,
                           prompt_cog=prompt_cog, cog=cog, pm=bot.project_manager)


def _interaction(channel):
    inter = MagicMock()
    inter.channel = channel
    inter.channel_id = channel.id
    inter.response = AsyncMock()
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock()
    return inter


def _replies(inter) -> str:
    parts = []
    for mock in (inter.response.send_message, inter.followup.send):
        for call in mock.await_args_list:
            parts.extend(str(a) for a in call.args)
            parts.extend(str(v) for v in call.kwargs.values())
    return "\n".join(parts)


def _sent(mock) -> str:
    return "\n".join(str(a) for call in mock.await_args_list for a in call.args)


def _agent_files(project_dir):
    d = project_dir / ".claude-bot" / "agents"
    return list(d.glob("*.json")) if d.is_dir() else []


# ── happy paths ──────────────────────────────────────────────────────────────

async def test_spawn_creates_sibling_thread_and_links_both_ways(env):
    update_project_state(env.project_dir, lambda s: s.update({"preferred_model": "opus"}))
    inter = _interaction(env.project_thread)

    agent = await env.cog.spawn(inter, "My Agent!", None, False, None)

    assert agent is not None
    assert agent.name == "my-agent"
    assert agent.feature_name == "my-agent"  # default feature = sanitized name
    assert agent.cwd == str(env.project_dir)
    assert agent.worktree is None and agent.branch is None
    # Sibling thread in the project thread's PARENT channel
    assert len(env.created) == 1
    new = env.created[0]
    assert new.create_kwargs["name"] == "agent: test-project / my-agent"
    assert new.create_kwargs["type"] == discord.ChannelType.public_thread
    assert agent.thread_id == new.id
    # Links both ways
    assert env.project_thread.mention in _sent(new.send)
    assert new.mention in _sent(env.project_thread.send)
    # Persisted + registered, preferred_model copied
    assert [a.name for a in load_agents(env.project_dir)] == ["my-agent"]
    assert env.pm.get_agent_by_thread(new.id) is agent
    assert load_project_state(env.project_dir, new.id)["preferred_model"] == "opus"
    # Feature started (absent) via the feature-init path in agent scope, in the agent thread
    call = env.prompt_cog.enqueue_feature_init.await_args
    assert call.args[0] is new
    assert call.args[1] == env.project_dir
    assert call.args[2] == "my-agent"
    assert call.args[3] == "start"
    assert call.kwargs["agent"] is agent


async def test_spawn_resumes_existing_feature(env):
    d = env.project_dir / ".claude" / "features"
    d.mkdir(parents=True)
    (d / "feat_x.json").write_text('{"name": "feat-x", "status": "suspended", "sessions": []}')
    inter = _interaction(env.project_thread)

    agent = await env.cog.spawn(inter, "bob", "feat-x", False, None)

    assert agent.feature_name == "feat-x"
    call = env.prompt_cog.enqueue_feature_init.await_args
    assert call.args[2] == "feat-x" and call.args[3] == "resume"


async def test_spawn_with_worktree_sets_cwd_and_branch(env):
    _init_repo(env.project_dir)
    base = worktree.current_branch(env.project_dir)
    inter = _interaction(env.project_thread)

    agent = await env.cog.spawn(inter, "alpha", None, True, None)

    expected = (env.tmp_path / ".agent-worktrees" / "test-project-alpha").resolve()
    assert agent is not None
    assert agent.worktree == str(expected)
    assert agent.cwd == str(expected)
    assert agent.branch == "agent/alpha"
    assert agent.base_branch == base
    assert expected.is_dir()
    assert worktree.branch_exists(env.project_dir, "agent/alpha")
    assert worktree.current_branch(expected) == "agent/alpha"


async def test_spawn_from_agent_thread_uses_project_base_branch(env):
    _init_repo(env.project_dir)
    base = worktree.current_branch(env.project_dir)
    first = await env.cog.spawn(_interaction(env.project_thread), "first", None, True, None)
    first_thread = env.created[0]
    # The first agent's worktree is on agent/first; a second spawn from its thread must still
    # default to the branch checked out in the MAIN project dir, and treat the project as parent.
    inter = _interaction(first_thread)

    second = await env.cog.spawn(inter, "second", None, True, None)

    assert second is not None
    assert second.base_branch == base
    assert second.project == "test-project"
    second_thread = env.created[1]
    assert second_thread.create_kwargs["name"] == "agent: test-project / second"
    # Links go to the project thread, not the spawning agent thread
    assert second_thread.mention in _sent(env.project_thread.send)
    assert env.project_thread.mention in _sent(second_thread.send)
    assert first.cwd != second.cwd


async def test_spawn_command_callback_runs_spawn(env):
    inter = _interaction(env.project_thread)
    await env.cog.spawn_agent.callback(env.cog, inter, "cmd", None, False, None)
    assert env.pm.get_agent_by_thread(env.created[0].id).name == "cmd"


async def test_feature_autocomplete_reuses_fuzzy_matcher(env):
    d = env.project_dir / ".claude" / "features"
    d.mkdir(parents=True)
    (d / "login_flow.json").write_text('{"name": "login-flow", "status": "active"}')
    (d / "zebra.json").write_text('{"name": "zebra", "status": "completed"}')
    inter = _interaction(env.project_thread)
    choices = await env.cog.spawn_agent_feature_autocomplete(inter, "login")
    assert [c.value for c in choices] == ["login-flow"]


# ── refusals: nothing created ────────────────────────────────────────────────

def _assert_nothing_created(env):
    assert env.created == []
    assert _agent_files(env.project_dir) == []
    assert env.pm._agents == {} or all(a.name == "alpha" for a in env.pm._agents.values())
    env.prompt_cog.enqueue_feature_init.assert_not_awaited()
    assert not (env.tmp_path / ".agent-worktrees").exists() or not any(
        (env.tmp_path / ".agent-worktrees").iterdir())


async def test_spawn_outside_project_thread_rejected(env):
    # A non-thread channel
    chan = MagicMock(spec=discord.TextChannel)
    chan.id = 123
    inter = _interaction(chan)
    assert await env.cog.spawn(inter, "x", None, False, None) is None
    assert "project thread" in _replies(inter)
    # A thread that is not a project/agent thread
    inter2 = _interaction(_thread(4242, env.parent))
    assert await env.cog.spawn(inter2, "x", None, False, None) is None
    assert "project thread" in _replies(inter2)
    _assert_nothing_created(env)


async def test_spawn_rejects_empty_sanitized_name(env):
    inter = _interaction(env.project_thread)
    assert await env.cog.spawn(inter, "../..", None, False, None) is None
    assert "name" in _replies(inter).lower()
    _assert_nothing_created(env)


async def test_spawn_refused_when_feature_held(env):
    update_project_state(env.project_dir, lambda s: s.update({"active_feature_name": "feat-x"}))
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "bob", "feat-x", False, None) is None

    text = _replies(inter)
    assert "feat-x" in text and "the project thread" in text
    _assert_nothing_created(env)


async def test_spawn_refused_when_feature_held_by_other_agent(env):
    existing = Agent(thread_id=5001, project="test-project", name="alpha", feature_name="shared",
                     cwd=str(env.project_dir))
    from core.agents import save_agent
    save_agent(env.project_dir, existing)
    env.pm.register_agent(existing)
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "beta", "shared", False, None) is None
    assert "agent alpha" in _replies(inter)
    assert env.created == []
    assert len(_agent_files(env.project_dir)) == 1


async def test_spawn_refused_for_duplicate_name_or_existing_branch(env):
    _init_repo(env.project_dir)
    existing = Agent(thread_id=5001, project="test-project", name="alpha", feature_name="alpha",
                     cwd=str(env.project_dir))
    env.pm.register_agent(existing)

    inter = _interaction(env.project_thread)
    assert await env.cog.spawn(inter, "Alpha", None, False, None) is None
    assert "already" in _replies(inter) and "alpha" in _replies(inter)

    _git(env.project_dir, "branch", "agent/beta")
    inter2 = _interaction(env.project_thread)
    assert await env.cog.spawn(inter2, "beta", None, True, None) is None
    assert "agent/beta" in _replies(inter2)

    _assert_nothing_created(env)
    assert worktree.branch_exists(env.project_dir, "agent/beta")  # untouched


async def test_spawn_refused_when_feature_has_live_cli_session(env, monkeypatch):
    monkeypatch.setattr(mcp_client, "get_features", AsyncMock(return_value=[
        {"name": "feat-x", "status": "active",
         "sessions": [{"session_id": "cli-0123456789abcdef", "status": "active"}]},
    ]))
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "bob", "feat-x", False, None) is None

    text = _replies(inter)
    assert "feat-x" in text and "cli-01234567" in text and "not owned by this bot" in text
    _assert_nothing_created(env)


async def test_spawn_ignores_ended_sessions_on_feature(env, monkeypatch):
    monkeypatch.setattr(mcp_client, "get_features", AsyncMock(return_value=[
        {"name": "feat-x", "status": "suspended",
         "sessions": [{"session_id": "old", "status": "suspended"}]},
    ]))
    agent = await env.cog.spawn(_interaction(env.project_thread), "bob", "feat-x", False, None)
    assert agent is not None


async def test_concurrent_spawns_on_same_feature_only_one_wins(env):
    orig = env.parent.create_thread.side_effect

    async def _slow_create(**kwargs):
        await asyncio.sleep(0)  # yield so the other spawn could interleave
        await asyncio.sleep(0)
        return await orig(**kwargs)
    env.parent.create_thread.side_effect = _slow_create
    i1, i2 = _interaction(env.project_thread), _interaction(env.project_thread)

    a, b = await asyncio.gather(
        env.cog.spawn(i1, "one", "shared", False, None),
        env.cog.spawn(i2, "two", "shared", False, None),
    )

    assert (a is None) != (b is None)
    assert len(env.created) == 1
    assert len(_agent_files(env.project_dir)) == 1
    assert "agent one" in _replies(i2) or "agent two" in _replies(i1)


@pytest.mark.parametrize("bad_base", ["--force", "-b", "no-such-branch"])
async def test_spawn_rejects_bad_base_branch_up_front(env, bad_base):
    _init_repo(env.project_dir)
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "alpha", None, True, bad_base) is None

    assert bad_base in _replies(inter)
    _assert_nothing_created(env)
    assert not worktree.branch_exists(env.project_dir, "agent/alpha")


async def test_schedule_agent_close_tolerates_cog_without_close_agent(env):
    import discord_cogs.claude_prompt as cp
    prompt_cog = cp.ClaudePromptCog(env.bot)
    env.bot.cogs["AgentCog"] = object()  # loaded, but no close_agent yet
    agent = Agent(thread_id=5001, project="test-project", name="a", feature_name="a",
                  cwd=str(env.project_dir))
    prompt_cog._schedule_agent_close(agent)  # must not raise
    assert prompt_cog._agent_close_tasks == set()


# ── rollback ─────────────────────────────────────────────────────────────────

async def test_spawn_cancelled_mid_way_rolls_back_and_reraises(env):
    _init_repo(env.project_dir)
    env.prompt_cog.enqueue_feature_init.side_effect = asyncio.CancelledError()
    inter = _interaction(env.project_thread)

    with pytest.raises(asyncio.CancelledError):
        await env.cog.spawn(inter, "alpha", None, True, None)

    new = env.created[0]
    new.delete.assert_awaited()
    assert not (env.tmp_path / ".agent-worktrees" / "test-project-alpha").exists()
    assert not worktree.branch_exists(env.project_dir, "agent/alpha")
    assert _agent_files(env.project_dir) == []
    assert env.pm.get_agent_by_thread(new.id) is None


async def test_spawn_rolls_back_on_feature_start_failure(env):
    _init_repo(env.project_dir)
    env.prompt_cog.enqueue_feature_init.side_effect = RuntimeError("boom")
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "alpha", None, True, None) is None

    new = env.created[0]
    new.delete.assert_awaited()
    wt = env.tmp_path / ".agent-worktrees" / "test-project-alpha"
    assert not wt.exists()
    assert not worktree.branch_exists(env.project_dir, "agent/alpha")  # created by this spawn
    assert not state_path(env.project_dir, new.id).exists()
    assert _agent_files(env.project_dir) == []
    assert env.pm.get_agent_by_thread(new.id) is None
    assert "boom" in _replies(inter)


async def test_spawn_rolls_back_on_thread_creation_failure(env):
    env.parent.create_thread.side_effect = discord.HTTPException(MagicMock(status=500), "nope")
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "alpha", None, False, None) is None

    assert _agent_files(env.project_dir) == []
    env.prompt_cog.enqueue_feature_init.assert_not_awaited()
    assert "failed" in _replies(inter).lower()


async def test_spawn_rolls_back_on_git_failure(env):
    _init_repo(env.project_dir)
    # The worktree path is already taken: git creates agent/alpha, then fails on the path.
    blocker = env.tmp_path / ".agent-worktrees" / "test-project-alpha"
    blocker.mkdir(parents=True)
    (blocker / "junk.txt").write_text("x")
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "alpha", None, True, None) is None

    env.created[0].delete.assert_awaited()
    assert (blocker / "junk.txt").exists()  # not ours, untouched
    assert not worktree.branch_exists(env.project_dir, "agent/alpha")  # branch created by this spawn removed
    assert _agent_files(env.project_dir) == []
    assert env.pm._agents == {}
    env.prompt_cog.enqueue_feature_init.assert_not_awaited()


async def test_spawn_rolls_back_when_welcome_message_fails(env):
    async def _create(**kwargs):
        t = _thread(7100, env.parent)
        t.create_kwargs = kwargs
        t.send.side_effect = discord.HTTPException(MagicMock(status=500), "send failed")
        env.created.append(t)
        return t
    env.parent.create_thread.side_effect = _create
    inter = _interaction(env.project_thread)

    assert await env.cog.spawn(inter, "alpha", None, False, None) is None

    env.created[0].delete.assert_awaited()
    assert _agent_files(env.project_dir) == []
    assert env.pm.get_agent_by_thread(7100) is None
    env.prompt_cog.enqueue_feature_init.assert_not_awaited()
