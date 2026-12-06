"""sync_projects keeps each dashboard project's discord_channel_id current."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from core.project_manager import ProjectManager
from core.state import update_project_state
from models.project import Project
from tests.bot.test_archive_threads import FakeThread


@pytest.fixture
def pm(tmp_path):
    with patch("core.project_manager.load_config", return_value={}), \
         patch("core.project_manager.get_projects", return_value={}):
        return ProjectManager(str(tmp_path), 1, 2)


def _existing_thread(thread_id):
    thread = FakeThread()
    thread.id = thread_id
    return thread


def _setup(pm, tmp_path, tracked, dirs):
    for d in dirs:
        (tmp_path / d).mkdir()
    pm._projects = {n: Project(name=n, thread_id=t) for n, t in tracked.items()}
    pm._thread_to_project = {t: n for n, t in tracked.items()}
    bot = MagicMock()
    guild = MagicMock()
    channel = MagicMock(spec=discord.TextChannel)
    guild.get_channel.return_value = channel
    guild.get_thread.side_effect = _existing_thread
    bot.get_guild.return_value = guild
    return bot, guild, channel


def _link(tmp_path, name, project_id):
    update_project_state(tmp_path / name, lambda s: s.__setitem__("bridgecrew_project_id", project_id))


def _sync(pm, bot, update, dashboard=()):
    with patch("core.project_manager.save_config"), \
         patch("core.bridgecrew_client.get_projects", return_value=list(dashboard)), \
         patch("core.bridgecrew_client.create_project", return_value=None), \
         patch("core.bridgecrew_client.update_project", update):
        return asyncio.run(pm.sync_projects(bot))


def test_sync_writes_thread_id(pm, tmp_path):
    bot, _, _ = _setup(pm, tmp_path, {"p": 11}, dirs=["p"])
    update = MagicMock(return_value=True)
    # Not linked yet: the link is made during this sync, then the id is written.
    _sync(pm, bot, update, dashboard=[{"name": "p", "project_id": "pid"}])
    update.assert_called_once_with("pid", {"discord_channel_id": "11"})


def test_sync_writes_new_id_after_recreate(pm, tmp_path):
    bot, guild, channel = _setup(pm, tmp_path, {"p": 11}, dirs=["p"])
    _link(tmp_path, "p", "pid")
    guild.get_thread.side_effect = None
    guild.get_thread.return_value = None
    bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone"))
    channel.create_thread = AsyncMock(return_value=MagicMock(id=33, send=AsyncMock()))
    update = MagicMock(return_value=True)
    results = _sync(pm, bot, update)
    assert results["p"] == "recreated"
    update.assert_called_once_with("pid", {"discord_channel_id": "33"})


def test_sync_survives_update_failure(pm, tmp_path, caplog):
    bot, _, _ = _setup(pm, tmp_path, {"a": 11, "b": 12}, dirs=["a", "b"])
    _link(tmp_path, "a", "pid-a")
    _link(tmp_path, "b", "pid-b")
    update = MagicMock(side_effect=RuntimeError("dashboard down"))
    results = _sync(pm, bot, update)
    assert results == {"a": "exists", "b": "exists"}
    assert update.call_count == 2
    assert "dashboard down" in caplog.text


@pytest.mark.parametrize("tracked", [{"old": 22}, {}])
def test_sync_skips_dashboard_archived_projects(pm, tmp_path, tracked):
    bot, _, channel = _setup(pm, tmp_path, tracked, dirs=["old"])
    _link(tmp_path, "old", "pid")
    channel.create_thread = AsyncMock(return_value=MagicMock(id=33, send=AsyncMock()))
    pm.archive_project_thread = AsyncMock(return_value="archived")
    update = MagicMock()
    _sync(pm, bot, update, dashboard=[{"name": "old", "status": "archived", "project_id": "pid"}])
    update.assert_not_called()


@pytest.mark.parametrize("tracked", [{"p": 11}, {}])
def test_sync_skips_when_no_thread(pm, tmp_path, tracked):
    bot, guild, channel = _setup(pm, tmp_path, tracked, dirs=["p"])
    _link(tmp_path, "p", "pid")
    guild.get_thread.side_effect = None
    guild.get_thread.return_value = None
    bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone"))
    channel.create_thread = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=500), "boom"))
    update = MagicMock()
    results = _sync(pm, bot, update)
    assert results["p"].startswith("failed to")
    update.assert_not_called()
