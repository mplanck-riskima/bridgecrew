"""Final-review minors: completion commit in worktrees, workspace context, dashboard channel
registration, unbind only on conflict, worktree name validation, repair hints, sync."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import discord_cogs.claude_prompt as cp
from core import worktree
from core.agents import save_agent
from core.project_manager import ProjectManager
from core.state import load_project_state, update_project_state
from core.worktree import WorktreeError
from models.agent import Agent
from models.project import Project
from tests.bot.test_agent_features import (  # noqa: F401  (env is a fixture)
    AGENT_A, _make_agent, _sent_text, _thread, env,
)


def _worktree_agent(e, tid=AGENT_A, name="a"):
    agent = _make_agent(e, tid, name)
    agent.worktree = agent.cwd
    agent.branch = f"agent/{name}"
    save_agent(e.project_dir, agent)
    return agent


# 1. completion prompt commits the CLAUDE.md edit in worktree agents
async def test_completion_prompt_tells_worktree_agent_to_commit(env):
    agent = _worktree_agent(env)
    await env.prompt_cog._feature_complete_impl(_thread(AGENT_A), env.project_dir, "feat-a", "s-old",
                                                agent=agent)
    prompt = env.bot.claude_runner.calls[0]["prompt"]
    assert "commit" in prompt and "agent/a" in prompt


async def test_completion_prompt_unchanged_without_worktree(env):
    await env.prompt_cog._feature_complete_impl(
        _thread(env.project.thread_id), env.project_dir, "feat-p", "s-parent")
    assert "git worktree" not in env.bot.claude_runner.calls[0]["prompt"]


# 2. the agent's working directory is an allowed directory
async def test_agent_workspace_context_allows_working_directory(env):
    agent = _make_agent(env, AGENT_A, "a")
    await env.prompt_cog._feature_init_impl(_thread(AGENT_A), env.project_dir, "feat-a", "resume",
                                            agent=agent)
    ctx = env.bot.claude_runner.calls[0]["workspace_context"]
    assert f"Your working directory `{agent.cwd}` is also one of the project directories" in ctx


# 4. an agent thread never registers itself as the project's dashboard channel
def _prompt_item(env, thread_id, agent=None):
    msg = MagicMock()
    msg.channel = _thread(thread_id)
    msg.guild = None
    msg.id = 1
    msg.author = "user"
    return cp.QueuedPrompt(message=msg, prompt="hi", project=env.project, agent=agent)


@pytest.mark.parametrize("in_agent", [True, False])
async def test_dashboard_channel_registration_skipped_for_agent_threads(env, in_agent):
    import core.bridgecrew_client as bc
    update_project_state(env.project_dir, lambda s: s.update(
        {"bridgecrew_project_id": "bc-1", "default_session_id": "s-parent"}))
    agent = _make_agent(env, AGENT_A, "a") if in_agent else None
    env.mcp.get_session_feature.side_effect = lambda pdir, sid, **kw: {"name": "feat-a" if in_agent else "feat-p"}
    update = MagicMock()
    with patch.object(bc, "update_project", update), \
         patch.object(bc, "get_project_prompt", MagicMock(return_value=("", "", ""))), \
         patch.object(bc, "report_activity", MagicMock()), \
         patch.object(bc, "get_project_default_feature", MagicMock(return_value=None), create=True):
        await env.prompt_cog._process_prompt(
            _prompt_item(env, AGENT_A if in_agent else env.project.thread_id, agent))
        await asyncio.sleep(0.05)
    registered = load_project_state(env.project_dir).get("discord_channel_registered", False)
    assert registered is (not in_agent)
    assert update.called is (not in_agent)


async def test_dashboard_channel_registration_sends_project_thread_id(env):
    import core.bridgecrew_client as bc
    update_project_state(env.project_dir, lambda s: s.update(
        {"bridgecrew_project_id": "bc-1", "default_session_id": "s-parent"}))
    env.mcp.get_session_feature.side_effect = lambda pdir, sid, **kw: {"name": "feat-p"}
    update = MagicMock()
    with patch.object(bc, "update_project", update), \
         patch.object(bc, "get_project_prompt", MagicMock(return_value=("", "", ""))), \
         patch.object(bc, "report_activity", MagicMock()), \
         patch.object(bc, "get_project_default_feature", MagicMock(return_value=None), create=True):
        # the prompt arrives somewhere other than the project thread
        await env.prompt_cog._process_prompt(_prompt_item(env, 424242))
        await asyncio.sleep(0.05)
    update.assert_called_once_with("bc-1", {"discord_channel_id": str(env.project.thread_id)})


# 5. a transient feature-mcp error does not unbind the agent from its feature
async def _prompt_needing_registration(env, result):
    agent = _make_agent(env, AGENT_A, "a")
    # feature-mcp doesn't know the session -> the state's active feature is registered after the run
    env.mcp.get_session_feature.side_effect = lambda pdir, sid, **kw: None
    env.mcp.register_feature_session.return_value = result
    await env.prompt_cog._process_prompt(_prompt_item(env, AGENT_A, agent))
    return agent


async def test_transient_registration_error_keeps_agent_binding(env):
    await _prompt_needing_registration(env, {"ok": False, "error": "feature-mcp unreachable"})
    env.mcp.register_feature_session.assert_awaited()
    state = load_project_state(env.project_dir, AGENT_A)
    assert state["active_feature_name"] == "feat-a"
    assert state["agent"]["feature_name"] == "feat-a"


async def test_registration_conflict_unbinds_agent(env):
    await _prompt_needing_registration(
        env, {"ok": False, "conflict": True, "conflicting_session_id": "cli-123456"})
    assert "active_feature_name" not in load_project_state(env.project_dir, AGENT_A)


# 7. worktree name validation
@pytest.fixture
def repo(tmp_path):
    import subprocess
    proj = tmp_path / "proj"
    proj.mkdir()
    for args in (["init"], ["config", "user.name", "T"], ["config", "user.email", "t@e.com"],
                 ["config", "commit.gpgsign", "false"]):
        subprocess.run(["git", *args], cwd=proj, check=True, capture_output=True)
    (proj / "a.txt").write_text("hi")
    subprocess.run(["git", "add", "a.txt"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=proj, check=True, capture_output=True)
    return proj


def test_worktree_rejects_trailing_newline_name(repo):
    assert not worktree._valid("alpha\n")
    with pytest.raises(WorktreeError, match="Invalid agent name"):
        worktree.create_worktree(repo, "proj", "alpha\n", "HEAD")


def test_worktree_clear_error_for_unusable_project_name(repo):
    with pytest.raises(WorktreeError, match="can't be used for a worktree"):
        worktree.create_worktree(repo, "my project", "alpha", "HEAD")


# Task 9: git worktree repair hint on kept worktrees after /archive-project
async def test_project_archive_note_includes_worktree_repair_hint(tmp_path):
    with patch("core.project_manager.load_config", return_value={}), \
         patch("core.project_manager.get_projects", return_value={}):
        pm = ProjectManager(str(tmp_path), 1, 2)
    (tmp_path / "p").mkdir()
    pm._projects = {"p": Project(name="p", thread_id=5)}
    agent = Agent(thread_id=11, project="p", name="d", feature_name="d", cwd=str(tmp_path / "p"),
                  worktree=str(tmp_path / "wt"), branch="agent/d")
    pm.register_agent(agent)
    bot = MagicMock()
    bot.cogs = {"AgentCog": MagicMock(close_agent=AsyncMock(return_value="kept-dirty"))}
    notes = await pm.close_project_agents(bot, "p")
    assert "git worktree repair" in notes[0] and ".archived/p" in notes[0]


# Task 5: sync doesn't replace live Agent objects
def test_load_agents_from_disk_keeps_live_agent_objects(tmp_path):
    (tmp_path / "proj").mkdir()
    with patch("core.project_manager.load_config", return_value={}), \
         patch("core.project_manager.get_projects", return_value={"proj": Project("proj", 100)}):
        pm = ProjectManager(str(tmp_path), 1, 2)
    agent = Agent(thread_id=200, project="proj", name="a", feature_name="f", cwd=str(tmp_path / "proj"))
    save_agent(tmp_path / "proj", agent)
    pm.register_agent(agent)
    agent.session_id = "live-only"
    pm.load_agents_from_disk()
    assert pm.get_agent_by_thread(200) is agent
