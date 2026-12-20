"""/kill-agents: close and archive every active agent of a project in one go."""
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
    env.threads[thread_id] = FakeThread(thread_id)
    return agent


async def _run(env, channel):
    inter = _interaction(channel)
    await env.cog.kill_agents.callback(env.cog, inter)
    return inter


async def test_closes_and_archives_every_active_agent_of_the_project(env):
    a = _add(env, 7001, "alpha")
    b = _add(env, 7002, "beta")
    other = _add(env, 7003, "stranger", project="some-other-project")

    inter = await _run(env, env.threads[PROJECT_THREAD])

    assert a.status == "closed" and b.status == "closed"
    assert other.status == "active"
    env.threads[7001].edit.assert_awaited_once_with(archived=True, locked=True)
    env.threads[7002].edit.assert_awaited_once_with(archived=True, locked=True)
    text = _replies(inter)
    assert "alpha" in text and "beta" in text and "stranger" not in text


async def test_works_from_an_agent_thread(env):
    _add(env, AGENT_THREAD, "alpha")
    _add(env, 7002, "beta")

    await _run(env, env.threads[AGENT_THREAD])

    assert env.pm.agents_for_project(env.project.name) == []


async def test_reports_agents_kept_open_for_dirty_worktrees(env, monkeypatch):
    a = _add(env, 7001, "alpha")
    _add(env, 7002, "beta")

    async def fake_close(agent, **kwargs):
        return "kept-dirty" if agent is a else "closed"

    monkeypatch.setattr(env.cog, "close_agent", fake_close)
    text = _replies(await _run(env, env.threads[PROJECT_THREAD]))

    assert "1 of 2" in text
    assert "alpha" in text and "uncommitted" in text


async def test_one_failing_close_does_not_stop_the_rest(env, monkeypatch):
    a = _add(env, 7001, "alpha")
    b = _add(env, 7002, "beta")
    closed = []

    async def fake_close(agent, **kwargs):
        if agent is a:
            raise RuntimeError("boom")
        closed.append(agent)
        return "closed"

    monkeypatch.setattr(env.cog, "close_agent", fake_close)
    text = _replies(await _run(env, env.threads[PROJECT_THREAD]))

    assert closed == [b]
    assert "alpha" in text and "boom" in text


async def test_no_agents_says_so(env):
    text = _replies(await _run(env, env.threads[PROJECT_THREAD]))
    assert "No active agents" in text


async def test_outside_a_project_thread_is_refused(env):
    inter = await _run(env, FakeThread(123456))
    assert "project thread" in _replies(inter)
