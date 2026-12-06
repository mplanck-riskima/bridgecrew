"""/create-ticket command and bridgecrew_client.create_ticket."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from core import bridgecrew_client
from core.agents import save_agent
from core.state import update_project_state
from discord_cogs.tickets import TicketCog
from models.agent import Agent

AGENT_TID = 7001


def _inter(tid=999):
    inter = MagicMock()
    ch = MagicMock(spec=discord.Thread)
    ch.id = tid
    inter.channel = ch
    inter.user = SimpleNamespace(display_name="Max")
    inter.response = AsyncMock()
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock()
    return inter


@pytest.fixture
def env(fake_bot, monkeypatch):
    bot, project, tmp_path = fake_bot
    project_dir = tmp_path / project.name
    update_project_state(project_dir, lambda s: s.update({"bridgecrew_project_id": "p-1"}))
    calls = []

    def fake_create(*args):
        calls.append(args)
        return {"id": "abcdef1234567890"}
    monkeypatch.setattr(bridgecrew_client, "create_ticket", fake_create)
    # Never reach a real feature-mcp server: it would register these temp projects
    from core import mcp_client

    async def _none(*a, **k):
        return None

    async def _empty(*a, **k):
        return []
    monkeypatch.setattr(mcp_client, "get_session_feature", _none)
    monkeypatch.setattr(mcp_client, "get_features", _empty)
    return SimpleNamespace(bot=bot, project=project, project_dir=project_dir, calls=calls,
                           cog=TicketCog(bot), tmp_path=tmp_path)


def _sent(inter):
    return [(c.args[0], c.kwargs.get("ephemeral")) for c in inter.followup.send.call_args_list]


async def test_create_ticket_in_project_thread_calls_client_with_project_thread_id(env):
    inter = _inter()
    await env.cog.create_ticket.callback(env.cog, inter, "  Fix it ", "details")
    assert env.calls == [("p-1", "Fix it", "details", "999", "Max")]
    inter.response.defer.assert_awaited_once()
    text, eph = _sent(inter)[0]
    assert "`abcdef12`" in text and "Fix it (backlog)" in text and not eph


async def test_create_ticket_from_agent_thread_uses_project_thread(env):
    cwd = env.tmp_path / "wt"
    cwd.mkdir()
    agent = Agent(thread_id=AGENT_TID, project=env.project.name, name="a", feature_name="f",
                  cwd=str(cwd), worktree=str(cwd), branch="agent/a", session_id="s")
    save_agent(env.project_dir, agent)
    env.bot.project_manager.register_agent(agent)
    inter = _inter(AGENT_TID)
    await env.cog.create_ticket.callback(env.cog, inter, "T")
    assert env.calls[0][3] == "999"


async def test_refuses_outside_project_thread(env):
    inter = _inter(5555)
    await env.cog.create_ticket.callback(env.cog, inter, "T")
    assert env.calls == []
    text, eph = _sent(inter)[0]
    assert "inside a project thread" in text and eph


async def test_refuses_when_project_not_linked_to_dashboard(env):
    update_project_state(env.project_dir, lambda s: s.pop("bridgecrew_project_id", None))
    inter = _inter()
    await env.cog.create_ticket.callback(env.cog, inter, "T")
    assert env.calls == []
    text, eph = _sent(inter)[0]
    assert "isn't linked" in text and eph


async def test_reports_error_when_dashboard_returns_none(env, monkeypatch):
    monkeypatch.setattr(bridgecrew_client, "create_ticket", lambda *a: None)
    inter = _inter()
    await env.cog.create_ticket.callback(env.cog, inter, "T")
    text, eph = _sent(inter)[0]
    assert "Nothing was saved" in text and eph


@pytest.mark.parametrize("title", ["", "   ", "x" * 121])
async def test_title_validation(env, title):
    inter = _inter()
    await env.cog.create_ticket.callback(env.cog, inter, title)
    assert env.calls == []
    assert inter.response.send_message.await_args.kwargs["ephemeral"] is True


async def test_description_truncated_or_refused_over_4000(env):
    inter = _inter()
    await env.cog.create_ticket.callback(env.cog, inter, "T", "d" * 4001)
    assert env.calls == []
    assert inter.response.send_message.await_args.kwargs["ephemeral"] is True
    inter2 = _inter()
    await env.cog.create_ticket.callback(env.cog, inter2, "T", "d" * 4000)
    assert len(env.calls) == 1


def test_captains_only_gate_present(env):
    assert env.cog.create_ticket.name == "create-ticket"
    assert len(env.cog.create_ticket.checks) == 1


def test_client_create_ticket_posts_expected_body_and_handles_failure(monkeypatch):
    monkeypatch.setattr(bridgecrew_client, "_API_URL", "http://x")
    monkeypatch.setattr(bridgecrew_client, "_API_KEY", "k")
    seen = {}

    def ok(url, headers, json, timeout):
        seen.update(url=url, headers=headers, json=json, timeout=timeout)
        return SimpleNamespace(status_code=201, json=lambda: {"id": "t1"})
    monkeypatch.setattr(bridgecrew_client.httpx, "post", ok)
    assert bridgecrew_client.create_ticket("p", "T", "D", "9", "Max") == {"id": "t1"}
    assert seen["url"] == "http://x/api/tickets" and seen["timeout"] == 10
    assert seen["headers"]["Authorization"] == "Bearer k"
    assert seen["json"] == {"project_id": "p", "title": "T", "description": "D",
                            "discord_channel_id": "9", "reporter_name": "Max"}

    monkeypatch.setattr(bridgecrew_client.httpx, "post",
                        lambda *a, **k: SimpleNamespace(status_code=422, json=lambda: {}))
    assert bridgecrew_client.create_ticket("p", "T", "D", "9", "Max") is None

    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(bridgecrew_client.httpx, "post", boom)
    assert bridgecrew_client.create_ticket("p", "T", "D", "9", "Max") is None

    monkeypatch.setattr(bridgecrew_client, "_API_KEY", "")
    assert bridgecrew_client.create_ticket("p", "T", "D", "9", "Max") is None


def _assert_no_mentions(am):
    assert isinstance(am, discord.AllowedMentions)
    assert am.everyone is False and am.users is False and am.roles is False and am.replied_user is False


async def test_success_reply_suppresses_mentions(env):
    inter = _inter()
    await env.cog.create_ticket.callback(env.cog, inter, "@everyone <@&1> <@2> [order]")
    call = inter.followup.send.call_args_list[0]
    assert "@everyone" in call.args[0] and call.kwargs.get("ephemeral") is False
    _assert_no_mentions(call.kwargs.get("allowed_mentions"))


async def test_error_replies_also_suppress_mentions(env):
    inter = _inter(5555)
    await env.cog.create_ticket.callback(env.cog, inter, "T")
    _assert_no_mentions(inter.followup.send.call_args_list[0].kwargs.get("allowed_mentions"))


@pytest.mark.parametrize("resp", [{}, {"id": ""}, {"id": None}])
async def test_success_without_id_omits_id_fragment(env, monkeypatch, resp):
    monkeypatch.setattr(bridgecrew_client, "create_ticket", lambda *a: resp)
    inter = _inter()
    await env.cog.create_ticket.callback(env.cog, inter, "Fix it")
    text, eph = _sent(inter)[0]
    assert text.startswith("🎫 Ticket created: Fix it (backlog)") and not eph
    assert "``" not in text and "None" not in text


@pytest.fixture
def feats(monkeypatch):
    """Fake feature-mcp: set feats.list; no session-bound feature."""
    from core import mcp_client
    box = SimpleNamespace(list=[], boom=False)

    async def _features(project_dir):
        if box.boom:
            raise RuntimeError("mcp down")
        return box.list

    async def _session(*a, **k):
        return None
    monkeypatch.setattr(mcp_client, "get_features", _features)
    monkeypatch.setattr(mcp_client, "get_session_feature", _session)
    return box


def _active(env, name):
    update_project_state(env.project_dir, lambda s: s.__setitem__("active_feature_name", name))


@pytest.mark.parametrize("status,expected", [("active", ("billing",)), ("completed", ())])
async def test_ticket_records_threads_open_feature(env, feats, status, expected):
    _active(env, "billing")
    feats.list = [{"name": "billing", "status": status}]
    await env.cog.create_ticket.callback(env.cog, _inter(), "T")
    assert env.calls[0][5:] == expected


async def test_ticket_from_agent_thread_records_agents_feature(env, feats):
    cwd = env.tmp_path / "wt2"
    cwd.mkdir()
    agent = Agent(thread_id=AGENT_TID, project=env.project.name, name="a", feature_name="agent-feat",
                  cwd=str(cwd), worktree=str(cwd), branch="agent/a", session_id="s")
    save_agent(env.project_dir, agent)
    env.bot.project_manager.register_agent(agent)
    _active(env, "billing")
    feats.list = [{"name": "billing", "status": "active"}, {"name": "agent-feat", "status": "active"}]
    await env.cog.create_ticket.callback(env.cog, _inter(AGENT_TID), "T")
    assert env.calls[0][5:] == ("agent-feat",)


async def test_ticket_still_created_when_feature_lookup_fails(env, feats):
    _active(env, "billing")
    feats.boom = True
    await env.cog.create_ticket.callback(env.cog, _inter(), "T")
    assert len(env.calls) == 1 and env.calls[0][5:] == ()
