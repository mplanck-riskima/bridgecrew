"""Task 6: prompts in an agent thread run in the agent's scope."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import core.mcp_client as mcp_client
import core.usage_tracker as usage_tracker
import discord_cogs.claude_prompt as cp
from core.agents import save_agent
from core.state import load_project_state, update_project_state
from models.agent import Agent
from models.session import StreamEvent

AGENT_A = 5001
AGENT_B = 5002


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

    get_sf = AsyncMock(side_effect=lambda pdir, sid, **kw: {"name": "feat-a", "session_id": sid})
    monkeypatch.setattr(mcp_client, "get_session_feature", get_sf)
    monkeypatch.setattr(mcp_client, "get_features", AsyncMock(return_value=[]))
    monkeypatch.setattr(mcp_client, "start_feature_session", AsyncMock())
    monkeypatch.setattr(mcp_client, "resume_feature_session", AsyncMock())
    monkeypatch.setattr(mcp_client, "post_cost", AsyncMock())

    cog = cp.ClaudePromptCog(bot)
    return bot, cog, project, project_dir, tmp_path, get_sf


def _make_agent(bot, project, project_dir, tmp_path, thread_id, name, session="s-old"):
    cwd = tmp_path / f"wt-{name}"
    cwd.mkdir()
    agent = Agent(thread_id=thread_id, project=project.name, name=name,
                  feature_name=f"feat-{name}", cwd=str(cwd))
    save_agent(project_dir, agent)
    bot.project_manager.register_agent(agent)

    def _seed(s):
        s["default_session_id"] = session
        s["active_feature_name"] = f"feat-{name}"
    update_project_state(project_dir, _seed, agent_id=thread_id)
    return agent


def _make_message(bot, thread_id, text="do the thing"):
    msg = MagicMock()
    msg.author = MagicMock()
    msg.mentions = [bot.user]
    msg.content = f"<@{bot.user.id}> {text}"
    msg.flags.voice = False
    msg.attachments = []
    msg.guild = None
    msg.id = thread_id * 10
    msg.add_reaction = AsyncMock()
    channel = MagicMock(spec=discord.Thread)
    channel.id = thread_id
    channel.send = AsyncMock()
    msg.channel = channel
    return msg


def _result(session_id, cost=0.5):
    return [
        StreamEvent(type="text", content="ok"),
        StreamEvent(type="result", session_id=session_id, cost_usd=cost,
                    input_tokens=1000, output_tokens=10, model="claude-test"),
    ]


async def _drain(cog, timeout=3.0):
    workers = [w for w in cog._workers.values() if not w.done()]
    if not workers:
        return
    _, pending = await asyncio.wait(workers, timeout=timeout)
    for w in pending:
        w.cancel()
    assert not pending, "worker did not finish (blocked?)"


async def test_agent_prompt_runs_in_agent_cwd(env):
    bot, cog, project, project_dir, tmp_path, get_sf = env
    agent = _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a")
    bot.claude_runner.events = _result("s-new")

    await cog.on_message(_make_message(bot, AGENT_A))
    await _drain(cog)

    assert len(bot.claude_runner.calls) == 1
    call = bot.claude_runner.calls[0]
    assert Path(call["project_dir"]) == Path(agent.cwd)
    assert call["thread_id"] == AGENT_A
    assert call["session_id"] == "s-old"
    # Feature lookup uses the MAIN project dir with the agent's session id
    # (agent scope never uses the "any active feature" fallback)
    get_sf.assert_awaited_with(project_dir, "s-old", fallback=False)
    # System context tells Claude the main project_dir for feature_* calls
    assert f"project_dir='{project_dir}'" in call["workspace_context"]


async def test_scope_for_non_agent_thread_is_project_scope(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    proj, pdir, run_dir, agent_id = cog._scope_for(project.thread_id)
    assert proj is project
    assert pdir == project_dir and run_dir == project_dir
    assert agent_id is None


async def test_agent_session_id_saved_to_agent_file_not_project_state(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    update_project_state(project_dir, lambda s: s.__setitem__("default_session_id", "s-parent"))
    _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a")
    bot.claude_runner.events = _result("s-new")

    await cog.on_message(_make_message(bot, AGENT_A))
    await _drain(cog)

    agent_state = load_project_state(project_dir, agent_id=AGENT_A)
    assert agent_state["default_session_id"] == "s-new"
    assert agent_state["model"] == "claude-test"
    assert agent_state["agent"]["thread_id"] == AGENT_A  # agent record untouched
    project_state = load_project_state(project_dir)
    assert project_state["default_session_id"] == "s-parent"
    assert "model" not in project_state


async def test_two_agent_threads_run_concurrently(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a", session="s-a")
    _make_agent(bot, project, project_dir, tmp_path, AGENT_B, "b", session="s-b")
    runner = bot.claude_runner
    runner.gate = asyncio.Event()
    runner.events = lambda kw: _result(kw["session_id"] + "-2")

    await cog.on_message(_make_message(bot, AGENT_A))
    await cog.on_message(_make_message(bot, AGENT_B))
    for _ in range(100):
        if len(runner.calls) == 2:
            break
        await asyncio.sleep(0.01)
    # Both runs started while neither had finished
    assert {c["thread_id"] for c in runner.calls} == {AGENT_A, AGENT_B}
    runner.gate.set()
    await _drain(cog)

    assert load_project_state(project_dir, AGENT_A)["default_session_id"] == "s-a-2"
    assert load_project_state(project_dir, AGENT_B)["default_session_id"] == "s-b-2"


async def test_closed_agent_thread_message_ignored(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a")
    bot.project_manager.close_agent_record(AGENT_A)

    await cog.on_message(_make_message(bot, AGENT_A))
    await _drain(cog)

    assert bot.claude_runner.calls == []
    assert AGENT_A not in cog._queues


async def test_queued_prompt_for_agent_closed_before_run_is_skipped(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    agent = _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a")
    item = cp.QueuedPrompt(message=_make_message(bot, AGENT_A), prompt="x",
                           project=project, agent=agent)
    bot.project_manager.close_agent_record(AGENT_A)

    await cog._process_prompt(item)

    assert bot.claude_runner.calls == []


async def test_agent_cost_rolls_up_into_project_state(env):
    bot, cog, project, project_dir, tmp_path, _ = env
    update_project_state(project_dir, lambda s: s.__setitem__("_session_cost_s-new", 0.0))
    _make_agent(bot, project, project_dir, tmp_path, AGENT_A, "a")
    bot.claude_runner.events = _result("s-new", cost=0.75)

    await cog.on_message(_make_message(bot, AGENT_A))
    await _drain(cog)

    agent_state = load_project_state(project_dir, AGENT_A)
    assert agent_state["_session_cost_s-new"] == pytest.approx(0.75)
    project_state = load_project_state(project_dir)
    assert project_state["_session_cost_s-new"] == pytest.approx(0.75)

    # A second run with a higher accumulated total adds only the delta
    bot.claude_runner.events = _result("s-new", cost=1.0)
    await cog.on_message(_make_message(bot, AGENT_A))
    await _drain(cog)
    assert load_project_state(project_dir, AGENT_A)["_session_cost_s-new"] == pytest.approx(1.0)
    assert load_project_state(project_dir)["_session_cost_s-new"] == pytest.approx(1.0)


async def test_project_thread_prompt_unchanged(env):
    bot, cog, project, project_dir, tmp_path, get_sf = env
    def _seed(s):
        s["default_session_id"] = "s-proj"
        s["active_feature_name"] = "feat-p"
    update_project_state(project_dir, _seed)
    bot.claude_runner.events = _result("s-proj-2", cost=0.25)

    await cog.on_message(_make_message(bot, project.thread_id))
    await _drain(cog)

    call = bot.claude_runner.calls[0]
    assert Path(call["project_dir"]) == project_dir
    assert "Agent context" not in call["workspace_context"]
    get_sf.assert_awaited_with(project_dir, "s-proj")
    state = load_project_state(project_dir)
    assert state["default_session_id"] == "s-proj-2"
    assert state["_session_cost_s-proj-2"] == pytest.approx(0.25)
    assert not (project_dir / ".claude-bot" / "agents").exists()
