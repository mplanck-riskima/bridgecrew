"""Task 9: /close-agent, AgentCog.close_agent, and the project-archive cascade."""
import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

import discord_cogs.agents as agents_mod
from core import worktree
from core.agents import load_agents, save_agent
from core.project_manager import ProjectManager
from models.agent import Agent
from models.project import Project

PROJECT_THREAD = 999
AGENT_THREAD = 7001


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(path):
    _git(path, "init")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "a.txt").write_text("hi")
    (path / ".gitignore").write_text(".claude-bot/\n.claude/\n")
    _git(path, "add", "a.txt", ".gitignore")
    _git(path, "commit", "-m", "init")


class FakeThread(discord.Thread):
    """Thread stand-in passing isinstance checks, recording sends and edits."""

    def __init__(self, thread_id, archived=False, locked=False):
        self.id = thread_id
        self._archived = archived
        self._locked = locked
        self.send = AsyncMock()

        async def _edit(**kwargs):
            self._archived = kwargs.get("archived", self._archived)
            self._locked = kwargs.get("locked", self._locked)
        self.edit = AsyncMock(side_effect=_edit)

    archived = property(lambda self: self._archived)
    locked = property(lambda self: self._locked)
    mention = property(lambda self: f"<#{self.id}>")
    name = property(lambda self: f"thread-{self.id}")


class FakePromptCog:
    def __init__(self):
        self._queues = {}
        self._workers = {}
        self._current_items = {}
        self._system_run_labels = {}
        self.enqueue_close_agent = AsyncMock(return_value=False)


def _sent(mock) -> str:
    return "\n".join(str(a) for call in mock.await_args_list for a in call.args)


@pytest.fixture(autouse=True)
def fake_mcp(monkeypatch):
    """Never talk to a real feature-mcp server from these tests."""
    import core.mcp_client as mcp_client
    m = SimpleNamespace(abandon_feature_sessions=AsyncMock(return_value=1),
                        get_features=AsyncMock(return_value=[]))
    monkeypatch.setattr(mcp_client, "abandon_feature_sessions", m.abandon_feature_sessions)
    monkeypatch.setattr(mcp_client, "get_features", m.get_features)
    return m


def _write_feature(project_dir, name, status):
    import json
    d = project_dir / ".claude" / "features"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps({"name": name, "status": status, "sessions": []}))


@pytest.fixture
def env(fake_bot):
    bot, project, tmp_path = fake_bot
    project_dir = tmp_path / project.name
    threads = {PROJECT_THREAD: FakeThread(PROJECT_THREAD), AGENT_THREAD: FakeThread(AGENT_THREAD)}
    bot.get_channel = lambda tid: threads.get(tid)
    prompt_cog = FakePromptCog()
    bot.cogs["ClaudePromptCog"] = prompt_cog
    cog = agents_mod.AgentCog(bot)
    bot.cogs["AgentCog"] = cog
    return SimpleNamespace(bot=bot, project=project, project_dir=project_dir, tmp_path=tmp_path,
                           threads=threads, thread=threads[AGENT_THREAD], prompt_cog=prompt_cog,
                           cog=cog, pm=bot.project_manager, runner=bot.claude_runner)


def _register(env, *, worktree_agent=False, name="worker"):
    wt_path = branch = None
    if worktree_agent:
        _init_repo(env.project_dir)
        wt_path, branch = worktree.create_worktree(env.project_dir, env.project.name, name, "HEAD")
    agent = Agent(thread_id=AGENT_THREAD, project=env.project.name, name=name, feature_name=name,
                  cwd=str(wt_path or env.project_dir),
                  worktree=str(wt_path) if wt_path else None, branch=branch,
                  base_branch="HEAD" if wt_path else None)
    save_agent(env.project_dir, agent)
    env.pm.register_agent(agent)
    return agent


def _interaction(channel):
    inter = MagicMock()
    inter.channel = channel
    inter.channel_id = getattr(channel, "id", None)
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


# ── close_agent ──────────────────────────────────────────────────────────────

async def test_close_cancels_run_clears_queue_and_archives(env):
    agent = _register(env)
    env.runner._busy.add(AGENT_THREAD)
    queue = asyncio.Queue()
    items = [SimpleNamespace(cancelled=False), SimpleNamespace(cancelled=False)]
    for it in items:
        queue.put_nowait(it)
    env.prompt_cog._queues[AGENT_THREAD] = queue
    worker = asyncio.create_task(asyncio.sleep(3600))
    env.prompt_cog._workers[AGENT_THREAD] = worker
    env.prompt_cog._system_run_labels[AGENT_THREAD] = "x"

    result = await env.cog.close_agent(agent)

    assert result == "closed"
    assert not env.runner.is_busy(AGENT_THREAD)
    assert all(it.cancelled for it in items)
    assert AGENT_THREAD not in env.prompt_cog._queues
    assert AGENT_THREAD not in env.prompt_cog._workers
    assert worker.cancelled()
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is None
    assert agent.status == "closed"
    assert "worker" in _sent(env.thread.send)
    env.thread.edit.assert_awaited_once_with(archived=True, locked=True)


async def test_close_removes_clean_worktree_keeps_branch(env):
    agent = _register(env, worktree_agent=True)
    wt = Path(agent.worktree)
    assert wt.is_dir()

    result = await env.cog.close_agent(agent)

    assert result == "closed"
    assert not wt.exists()
    assert worktree.branch_exists(env.project_dir, "agent/worker")
    assert "agent/worker" in _sent(env.thread.send)  # tells the user which branch to merge
    env.thread.edit.assert_awaited_once_with(archived=True, locked=True)
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is None


async def test_close_dirty_worktree_keeps_thread_open_with_note(env):
    agent = _register(env, worktree_agent=True)
    wt = Path(agent.worktree)
    (wt / "new.txt").write_text("uncommitted")

    result = await env.cog.close_agent(agent)

    assert result == "kept-dirty"
    assert (wt / "new.txt").exists()
    note = _sent(env.thread.send)
    assert str(wt) in note and "agent/worker" in note
    env.thread.edit.assert_not_awaited()
    assert agent.status == "active"
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is agent
    assert [a.status for a in load_agents(env.project_dir)] == ["active"]


async def test_rerun_close_after_cleaning_finishes(env):
    agent = _register(env, worktree_agent=True)
    wt = Path(agent.worktree)
    (wt / "new.txt").write_text("uncommitted")
    assert await env.cog.close_agent(agent) == "kept-dirty"

    (wt / "new.txt").unlink()
    assert await env.cog.close_agent(agent) == "closed"

    assert not wt.exists()
    assert worktree.branch_exists(env.project_dir, "agent/worker")
    env.thread.edit.assert_awaited_once_with(archived=True, locked=True)


async def test_close_twice_concurrently_is_idempotent(env):
    agent = _register(env, worktree_agent=True)

    results = await asyncio.gather(env.cog.close_agent(agent), env.cog.close_agent(agent))

    assert results == ["closed", "closed"]
    env.thread.edit.assert_awaited_once_with(archived=True, locked=True)
    assert env.thread.send.await_count == 1


async def test_close_does_not_cancel_its_own_calling_worker(env):
    """The feature-complete hook may run close_agent while the agent's worker is finishing."""
    agent = _register(env)

    async def _worker():
        await env.cog.close_agent(agent)
        return "finished"
    task = asyncio.create_task(_worker())
    env.prompt_cog._workers[AGENT_THREAD] = task
    assert await task == "finished"
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is None


# ── /close-agent command ─────────────────────────────────────────────────────

async def test_close_agent_command_enqueues_instead_of_closing_directly(env):
    agent = _register(env)
    inter = _interaction(env.thread)
    await env.cog.close_agent_cmd.callback(env.cog, inter)
    env.prompt_cog.enqueue_close_agent.assert_awaited_once_with(env.thread, agent)
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is not None  # the queue closes it, not the command
    assert "closing" in _replies(inter).lower()


async def test_close_agent_command_reports_when_queued_behind_work(env):
    _register(env)
    env.prompt_cog.enqueue_close_agent.return_value = True
    inter = _interaction(env.thread)
    await env.cog.close_agent_cmd.callback(env.cog, inter)
    assert "queued" in _replies(inter).lower()
    assert "discarded" in _replies(inter).lower()


async def test_queued_close_runs_after_current_work_and_discards_later_prompts(env):
    """Real ClaudePromptCog: close waits its turn, prompts behind it are dropped."""
    import discord_cogs.claude_prompt as cp
    agent = _register(env)
    real = cp.ClaudePromptCog(env.bot)
    env.bot.cogs["ClaudePromptCog"] = real
    env.bot.notify_worker_done = AsyncMock()
    order = []
    gate = asyncio.Event()

    async def fake_process(item):
        order.append(item.prompt)
        await gate.wait()

    real._process_prompt = fake_process
    ahead = SimpleNamespace(prompt="ahead", cancelled=False, queue_message=None)
    behind = SimpleNamespace(prompt="behind", cancelled=False, queue_message=None)
    real._queues[AGENT_THREAD] = asyncio.Queue()
    await real._queues[AGENT_THREAD].put(ahead)
    real._workers[AGENT_THREAD] = asyncio.create_task(real._worker(AGENT_THREAD))
    await asyncio.sleep(0)  # worker picks up "ahead" and blocks on the gate
    assert order == ["ahead"]

    assert await real.enqueue_close_agent(env.thread, agent) is True  # had to wait
    await real._queues[AGENT_THREAD].put(behind)
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is not None  # not closed yet

    gate.set()
    await asyncio.wait_for(real._workers.get(AGENT_THREAD) or asyncio.sleep(0), 5)
    for _ in range(50):
        if env.pm.get_agent_by_thread(AGENT_THREAD) is None:
            break
        await asyncio.sleep(0.05)
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is None
    assert order == ["ahead"]  # "behind" never ran
    assert behind.cancelled is True


@pytest.mark.parametrize("where", ["project", "text"])
async def test_close_agent_command_outside_agent_thread_rejected(env, where):
    _register(env)
    channel = env.threads[PROJECT_THREAD] if where == "project" else MagicMock(spec=discord.TextChannel)
    inter = _interaction(channel)
    await env.cog.close_agent_cmd.callback(env.cog, inter)
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is not None
    assert "agent thread" in _replies(inter)
    for mock in (inter.response.send_message, inter.followup.send):
        for call in mock.await_args_list:
            assert call.kwargs.get("ephemeral") is True


# ── project archive cascade ──────────────────────────────────────────────────

@pytest.fixture
def real_pm(tmp_path):
    with patch("core.project_manager.load_config", return_value={}), \
         patch("core.project_manager.get_projects", return_value={}):
        pm = ProjectManager(str(tmp_path), 1, 2)
    (tmp_path / "p").mkdir()
    pm._projects = {"p": Project(name="p", thread_id=5)}
    pm._thread_to_project = {5: "p"}
    return pm


def _archive_env(pm, agents):
    threads = {5: FakeThread(5)}
    threads.update({a.thread_id: FakeThread(a.thread_id) for a in agents})
    bot = MagicMock()
    bot.project_manager = pm
    bot.claude_runner = MagicMock()
    bot.claude_runner.cancel = MagicMock(return_value=False)
    bot.get_channel = lambda tid: threads.get(tid)
    bot.cogs = {"ClaudePromptCog": FakePromptCog()}
    bot.cogs["AgentCog"] = agents_mod.AgentCog(bot)
    for a in agents:
        save_agent(pm.workspace / "p", a)
        pm.register_agent(a)
    return bot, threads


async def test_archiving_project_closes_its_agents(real_pm, tmp_path):
    a1 = Agent(thread_id=11, project="p", name="a1", feature_name="a1", cwd=str(tmp_path / "p"))
    a2 = Agent(thread_id=12, project="p", name="a2", feature_name="a2", cwd=str(tmp_path / "p"))
    bot, threads = _archive_env(real_pm, [a1, a2])

    assert await real_pm.archive_project_thread(bot, "p", 5) == "archived"

    assert real_pm.agents_for_project("p") == []
    assert {a.status for a in load_agents(tmp_path / "p")} == {"closed"}
    for tid in (11, 12, 5):
        threads[tid].edit.assert_awaited_once_with(archived=True, locked=True)


async def test_archiving_project_with_dirty_agent_still_archives_and_says_so(real_pm, tmp_path):
    project_dir = tmp_path / "p"
    _init_repo(project_dir)
    wt, branch = worktree.create_worktree(project_dir, "p", "dirty", "HEAD")
    (wt / "wip.txt").write_text("wip")
    agent = Agent(thread_id=11, project="p", name="dirty", feature_name="dirty", cwd=str(wt),
                  worktree=str(wt), branch=branch, base_branch="HEAD")
    bot, threads = _archive_env(real_pm, [agent])

    assert await real_pm.archive_project_thread(bot, "p", 5) == "archived"

    assert (wt / "wip.txt").exists()  # never delete uncommitted work
    assert real_pm.agents_for_project("p") == []
    threads[11].edit.assert_awaited_once_with(archived=True, locked=True)
    project_note = _sent(threads[5].send)
    assert str(wt) in project_note and branch in project_note
    assert str(wt) in _sent(threads[11].send)


async def test_archiving_project_without_agent_cog_still_closes_records(real_pm, tmp_path):
    agent = Agent(thread_id=11, project="p", name="a1", feature_name="a1", cwd=str(tmp_path / "p"))
    bot, threads = _archive_env(real_pm, [agent])
    bot.cogs.pop("AgentCog")

    assert await real_pm.archive_project_thread(bot, "p", 5) == "archived"
    assert real_pm.agents_for_project("p") == []
    assert [a.status for a in load_agents(tmp_path / "p")] == ["closed"]


def test_close_agent_record_does_not_recreate_vanished_project_dir(real_pm, tmp_path):
    agent = Agent(thread_id=11, project="gone", name="a", feature_name="a", cwd=str(tmp_path / "gone"))
    real_pm.register_agent(agent)
    real_pm.close_agent_record(11)
    assert not (tmp_path / "gone").exists()
    assert agent.status == "closed"


# ── I2: closing releases the agent's feature-mcp session lock ────────────────

async def test_close_abandons_sessions_of_uncompleted_feature(env, fake_mcp):
    agent = _register(env)
    _write_feature(env.project_dir, "worker", "active")

    assert await env.cog.close_agent(agent) == "closed"

    fake_mcp.abandon_feature_sessions.assert_awaited_once_with(env.project_dir, "worker")
    note = _sent(env.thread.send)
    assert "`worker`" in note and "not completed" in note
    assert '"status": "active"' in (env.project_dir / ".claude" / "features" / "worker.json").read_text()


async def test_close_after_feature_completed_does_not_abandon(env, fake_mcp):
    agent = _register(env)
    _write_feature(env.project_dir, "worker", "completed")

    assert await env.cog.close_agent(agent) == "closed"

    fake_mcp.abandon_feature_sessions.assert_not_awaited()
    assert "not completed" not in _sent(env.thread.send)


async def test_close_kept_dirty_does_not_abandon(env, fake_mcp):
    agent = _register(env, worktree_agent=True)
    _write_feature(env.project_dir, "worker", "active")
    (Path(agent.worktree) / "new.txt").write_text("uncommitted")

    assert await env.cog.close_agent(agent) == "kept-dirty"
    fake_mcp.abandon_feature_sessions.assert_not_awaited()


async def test_close_reports_failed_lock_release(env, fake_mcp):
    agent = _register(env)
    _write_feature(env.project_dir, "worker", "active")
    fake_mcp.abandon_feature_sessions.return_value = None

    assert await env.cog.close_agent(agent) == "closed"
    assert "/abandon-feature-sessions" in _sent(env.thread.send)


# ── I4: spawn rollback after a failed feature init ───────────────────────────

async def test_spawn_init_failed_removes_worktree_and_fresh_branch(env, fake_mcp):
    agent = _register(env, worktree_agent=True)
    _write_feature(env.project_dir, "worker", "active")

    await env.cog.spawn_init_failed(agent, "worker")

    assert not Path(agent.worktree).exists()
    assert not worktree.branch_exists(env.project_dir, "agent/worker")
    assert env.pm.get_agent_by_thread(AGENT_THREAD) is None
    fake_mcp.abandon_feature_sessions.assert_not_awaited()
    assert "worker" in _sent(env.threads[PROJECT_THREAD].send)


async def test_spawn_init_failed_keeps_branch_with_commits(env, fake_mcp):
    agent = _register(env, worktree_agent=True)
    wt = Path(agent.worktree)
    (wt / "b.txt").write_text("work")
    _git(wt, "add", "b.txt")
    _git(wt, "commit", "-m", "work")

    await env.cog.spawn_init_failed(agent, "worker")

    assert not wt.exists()
    assert worktree.branch_exists(env.project_dir, "agent/worker")
