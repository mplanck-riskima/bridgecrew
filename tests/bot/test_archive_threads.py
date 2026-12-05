"""Tests for archiving Discord threads of archived projects."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from core.project_manager import ProjectManager
from models.project import Project


class FakeThread(discord.Thread):
    """Minimal Thread stand-in passing isinstance checks."""

    def __init__(self, archived=False, locked=False):
        self._archived = archived
        self._locked = locked
        self.send = AsyncMock()
        self.edit = AsyncMock()

    archived = property(lambda self: self._archived)
    locked = property(lambda self: self._locked)


@pytest.fixture
def pm(tmp_path):
    with patch("core.project_manager.load_config", return_value={}), \
         patch("core.project_manager.get_projects", return_value={}):
        return ProjectManager(str(tmp_path), 1, 2)


def run(coro):
    return asyncio.run(coro)


def test_archives_and_locks_thread(pm):
    thread = FakeThread()
    bot = MagicMock()
    bot.get_channel.return_value = thread
    assert run(pm.archive_project_thread(bot, "p", 5)) == "archived"
    thread.send.assert_awaited_once()
    thread.edit.assert_awaited_once_with(archived=True, locked=True)


def test_already_archived_is_skipped(pm):
    thread = FakeThread(archived=True, locked=True)
    bot = MagicMock()
    bot.get_channel.return_value = thread
    assert run(pm.archive_project_thread(bot, "p", 5)) == "already archived"
    thread.edit.assert_not_awaited()


def test_missing_thread_does_not_raise(pm):
    bot = MagicMock()
    bot.get_channel.return_value = None
    bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone"))
    assert run(pm.archive_project_thread(bot, "p", 5)) == "not found"


def test_no_thread_id(pm):
    assert run(pm.archive_project_thread(MagicMock(), "p", None)) == "no thread"


def test_http_error_returns_failed(pm):
    thread = FakeThread()
    thread.edit.side_effect = discord.HTTPException(MagicMock(status=500), "boom")
    bot = MagicMock()
    bot.get_channel.return_value = thread
    assert run(pm.archive_project_thread(bot, "p", 5)) == "failed"


def _sync_setup(pm, tmp_path, tracked, dirs):
    for d in dirs:
        (tmp_path / d).mkdir()
    pm._projects = {n: Project(name=n, thread_id=t) for n, t in tracked.items()}
    pm._thread_to_project = {t: n for n, t in tracked.items()}
    bot = MagicMock()
    guild = MagicMock()
    guild.get_channel.return_value = MagicMock(spec=discord.TextChannel)
    guild.get_thread.return_value = None
    bot.get_guild.return_value = guild
    return bot


def test_sync_archives_thread_of_vanished_project(pm, tmp_path):
    bot = _sync_setup(pm, tmp_path, {"gone": 11}, dirs=[])
    pm.archive_project_thread = AsyncMock(return_value="archived")
    with patch("core.project_manager.save_config"), \
         patch("core.bridgecrew_client.get_projects", return_value=[]):
        results = run(pm.sync_projects(bot))
    pm.archive_project_thread.assert_awaited_once_with(bot, "gone", 11)
    assert results["gone"] == "removed (directory missing, thread archived)"
    assert "gone" not in pm.projects


def test_sync_skips_unreachable_workspace(pm, tmp_path):
    bot = _sync_setup(pm, tmp_path, {"gone": 11}, dirs=[])
    pm.archive_project_thread = AsyncMock()
    pm.workspace = tmp_path / "missing"
    with patch("core.project_manager.save_config"), \
         patch("core.bridgecrew_client.get_projects", return_value=[]):
        run(pm.sync_projects(bot))
    pm.archive_project_thread.assert_not_awaited()


def test_sync_archives_thread_of_dashboard_archived_project(pm, tmp_path):
    bot = _sync_setup(pm, tmp_path, {"old": 22}, dirs=["old"])
    pm.archive_project_thread = AsyncMock(return_value="archived")
    dash = [{"name": "old", "status": "archived", "project_id": "x"}]
    with patch("core.project_manager.save_config"), \
         patch("core.bridgecrew_client.get_projects", return_value=dash):
        results = run(pm.sync_projects(bot))
    pm.archive_project_thread.assert_awaited_once_with(bot, "old", 22)
    assert results["old"] == "archived in dashboard (thread archived)"
    assert "old" in pm.projects  # still tracked; thread just closed
