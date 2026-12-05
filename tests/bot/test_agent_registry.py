"""Tests for the ProjectManager agent registry."""
from unittest.mock import patch

import pytest

from core.agents import load_agents, save_agent
from core.project_manager import ProjectManager
from models.agent import Agent
from models.project import Project


@pytest.fixture
def pm(tmp_path):
    (tmp_path / "proj").mkdir()
    with patch("core.project_manager.load_config", return_value={}), \
         patch("core.project_manager.get_projects", return_value={"proj": Project("proj", 100)}):
        return ProjectManager(str(tmp_path), 1, 2)


def make_agent(tmp_path, thread_id=200, cwd=None):
    return Agent(thread_id=thread_id, project="proj", name="a", feature_name="f",
                 cwd=str(cwd or tmp_path / "proj"))


def test_agent_thread_resolves_to_parent_project(pm, tmp_path):
    agent = make_agent(tmp_path)
    pm.register_agent(agent)
    assert pm.get_agent_by_thread(200) is agent
    assert pm.get_project_by_thread(200).name == "proj"
    assert pm.agents_for_project("proj") == [agent]


def test_closed_agent_not_returned(pm, tmp_path):
    agent = make_agent(tmp_path)
    save_agent(tmp_path / "proj", agent)
    pm.register_agent(agent)
    pm.close_agent_record(200)
    assert pm.get_agent_by_thread(200) is None
    assert pm.get_project_by_thread(200) is None
    assert pm.agents_for_project("proj") == []
    assert load_agents(tmp_path / "proj")[0].status == "closed"


def test_load_marks_agent_closed_when_cwd_missing(pm, tmp_path):
    save_agent(tmp_path / "proj", make_agent(tmp_path, 200))
    save_agent(tmp_path / "proj", make_agent(tmp_path, 201, cwd=tmp_path / "gone"))
    pm.load_agents_from_disk()
    assert pm.get_agent_by_thread(200) is not None
    assert pm.get_agent_by_thread(201) is None
    statuses = {a.thread_id: a.status for a in load_agents(tmp_path / "proj")}
    assert statuses == {200: "active", 201: "closed"}


def test_project_thread_resolution_unchanged(pm):
    assert pm.get_project_by_thread(100).name == "proj"
    assert pm.get_project_by_thread(999) is None
    assert pm.get_agent_by_thread(100) is None


# --- thread-gone handling -------------------------------------------------
import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord


def _http_exc(cls):
    return cls(MagicMock(status=404 if cls is discord.NotFound else 500, reason="x"), "msg")


def _stub_bot(fetch_exc):
    bot = MagicMock()
    bot.get_channel.return_value = None
    bot.fetch_channel = AsyncMock(side_effect=fetch_exc)
    return bot


def test_thread_not_found_closes_agent(pm, tmp_path):
    agent = make_agent(tmp_path)
    save_agent(tmp_path / "proj", agent)
    pm.register_agent(agent)
    asyncio.run(pm._close_agents_with_missing_threads(_stub_bot(_http_exc(discord.NotFound))))
    assert pm.get_agent_by_thread(200) is None
    assert load_agents(tmp_path / "proj")[0].status == "closed"


def test_thread_fetch_error_keeps_agent_active(pm, tmp_path):
    agent = make_agent(tmp_path)
    save_agent(tmp_path / "proj", agent)
    pm.register_agent(agent)
    asyncio.run(pm._close_agents_with_missing_threads(_stub_bot(_http_exc(discord.HTTPException))))
    assert pm.get_agent_by_thread(200) is agent
    assert load_agents(tmp_path / "proj")[0].status == "active"


class _Thread(discord.Thread):
    def __init__(self):
        pass

    archived = property(lambda self: False)


def test_sync_projects_closes_agent_with_missing_thread(pm, tmp_path):
    save_agent(tmp_path / "proj", make_agent(tmp_path))
    bot = _stub_bot(_http_exc(discord.NotFound))
    guild = bot.get_guild.return_value
    guild.get_channel.return_value = MagicMock(spec=discord.TextChannel)
    guild.get_thread.return_value = _Thread()
    with patch("core.bridgecrew_client.get_projects", return_value=[]), \
         patch("core.bridgecrew_client.create_project", return_value=None), \
         patch("core.project_manager.save_config"):
        asyncio.run(pm.sync_projects(bot))
    assert pm.get_agent_by_thread(200) is None
    assert load_agents(tmp_path / "proj")[0].status == "closed"
