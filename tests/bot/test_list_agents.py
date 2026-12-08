"""/list-agents: show a project's active agent threads and what each is doing."""
import asyncio
from types import SimpleNamespace

import pytest

from models.agent import Agent
from tests.bot.test_close_agent import (  # noqa: F401  (env/fake_mcp are fixtures)
    AGENT_THREAD, PROJECT_THREAD, FakeThread, _interaction, _replies, env, fake_mcp,
)


def _add(env, thread_id, name, **kwargs):
    kwargs.setdefault("project", env.project.name)
    kwargs.setdefault("feature_name", f"{name}-feature")
    kwargs.setdefault("cwd", str(env.project_dir))
    agent = Agent(thread_id=thread_id, name=name, **kwargs)
    env.pm.register_agent(agent)
    return agent


async def _run(env, channel):
    inter = _interaction(channel)
    await env.cog.list_agents.callback(env.cog, inter)
    return inter


async def test_lists_each_agent_with_thread_feature_and_checkout(env):
    _add(env, 7001, "alpha")
    _add(env, 7002, "beta", branch="agent/beta", worktree="wt")
    inter = await _run(env, env.threads[PROJECT_THREAD])
    text = _replies(inter)
    assert "<#7001>" in text and "alpha-feature" in text and "shared checkout" in text
    assert "<#7002>" in text and "beta-feature" in text and "agent/beta" in text
    assert inter.response.send_message.await_args.kwargs["ephemeral"] is True


async def test_works_from_an_agent_thread(env):
    _add(env, AGENT_THREAD, "alpha")
    _add(env, 7002, "beta")
    text = _replies(await _run(env, env.threads[AGENT_THREAD]))
    assert "<#7002>" in text and f"<#{AGENT_THREAD}>" in text


async def test_excludes_other_projects_agents(env):
    _add(env, 7001, "alpha")
    _add(env, 7002, "stranger", project="some-other-project")
    assert "stranger" not in _replies(await _run(env, env.threads[PROJECT_THREAD]))


async def test_shows_busy_idle_and_waiting_count(env):
    _add(env, 7001, "alpha")
    _add(env, 7002, "beta")
    running = asyncio.get_running_loop().create_future()  # not done == worker alive
    queue = asyncio.Queue()
    queue.put_nowait(SimpleNamespace(cancelled=False))
    queue.put_nowait(SimpleNamespace(cancelled=True))
    env.prompt_cog._workers[7001] = running
    env.prompt_cog._queues[7001] = queue
    lines = _replies(await _run(env, env.threads[PROJECT_THREAD])).splitlines()
    alpha = next(line for line in lines if "<#7001>" in line)
    beta = next(line for line in lines if "<#7002>" in line)
    assert "busy" in alpha and "1 queued" in alpha
    assert "idle" in beta and "queued" not in beta
    running.cancel()


async def test_no_agents(env):
    assert "No active agents" in _replies(await _run(env, env.threads[PROJECT_THREAD]))


async def test_outside_a_project_thread(env):
    assert "inside a project thread" in _replies(await _run(env, FakeThread(12345)))


async def test_long_list_is_split_under_discord_limit(env):
    for i in range(40):
        _add(env, 8000 + i, f"agent-{i:02d}")
    inter = await _run(env, env.threads[PROJECT_THREAD])
    sent = [c.args[0] for m in (inter.response.send_message, inter.followup.send)
            for c in m.await_args_list]
    assert len(sent) > 1 and all(len(s) <= 2000 for s in sent)
    assert all(f"<#{8000 + i}>" in "\n".join(sent) for i in range(40))
