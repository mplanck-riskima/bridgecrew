"""The dashboard's project status follows what is in the workspace."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from core.project_manager import ProjectManager
from models.project import Project


class FakeThread(discord.Thread):
    def __init__(self):
        self.send = AsyncMock()
        self.edit = AsyncMock()
        self.id = 99

    archived = property(lambda self: False)
    locked = property(lambda self: False)


@pytest.fixture
def pm(tmp_path):
    with patch("core.project_manager.load_config", return_value={}), \
         patch("core.project_manager.get_projects", return_value={}):
        return ProjectManager(str(tmp_path), 1, 2)


def _rec(name, pid, status="active"):
    return {"name": name, "project_id": pid, "status": status}


def _sync(pm, tmp_path, records, dirs, tracked=()):
    """Run sync_projects against a fake dashboard; returns (results, update mock, create mock)."""
    for d in dirs:
        (tmp_path / d).mkdir()
    pm._projects = {n: Project(name=n, thread_id=99) for n in tracked}
    pm.archive_project_thread = AsyncMock(return_value="archived")
    pm._create_thread = AsyncMock(return_value=FakeThread())
    guild = MagicMock()
    guild.get_channel.return_value = MagicMock(spec=discord.TextChannel)
    guild.get_thread.return_value = FakeThread()
    bot = MagicMock()
    bot.get_guild.return_value = guild

    def fake_get(include_archived=False):
        return [r for r in records if include_archived or r["status"] != "archived"]

    def fake_update(project_id, updates):
        for r in records:
            if r["project_id"] == project_id:
                r.update(updates)
        return True

    update = MagicMock(side_effect=fake_update)
    create = MagicMock(return_value="new-id")
    with patch("core.project_manager.save_config"), \
         patch("core.project_manager.remove_project_from_config", return_value={}), \
         patch("core.bridgecrew_client.get_projects", side_effect=fake_get), \
         patch("core.bridgecrew_client.update_project", update), \
         patch("core.bridgecrew_client.create_project", create), \
         patch("core.bridgecrew_client.get_features_for_project", return_value=[]):
        results = asyncio.run(pm.sync_projects(bot))
    return results, update, create


def _status_calls(update):
    return {c.args[0]: c.args[1]["status"] for c in update.call_args_list if "status" in c.args[1]}


def test_sync_archives_dashboard_projects_without_a_folder(pm, tmp_path):
    records = [_rec("live", "1"), _rec("long-gone", "2"), _rec("just-removed", "3")]
    results, update, _ = _sync(pm, tmp_path, records, dirs=["live"], tracked=["live", "just-removed"])
    assert _status_calls(update) == {"2": "archived", "3": "archived"}
    assert results["long-gone"] == "archived on dashboard (no folder)"
    assert results["just-removed"] == "removed (directory missing, thread archived), archived on dashboard"


def test_sync_matches_folder_names_ignoring_case(pm, tmp_path):
    _, update, _ = _sync(pm, tmp_path, [_rec("Live", "1")], dirs=["live"])
    assert "1" not in _status_calls(update)


@pytest.mark.parametrize("workspace", ["missing", "empty"])
def test_sync_archives_nothing_when_workspace_looks_wrong(pm, tmp_path, workspace):
    if workspace == "missing":
        pm.workspace = tmp_path / "missing"
    _, update, _ = _sync(pm, tmp_path, [_rec("a", "1")], dirs=[])
    assert _status_calls(update) == {}


def test_sync_reactivates_a_restored_project_instead_of_duplicating(pm, tmp_path):
    records = [_rec("back", "1", "archived")]
    pm._config = {"dashboard_archived_by_bot": ["back"]}
    results, update, create = _sync(pm, tmp_path, records, dirs=["back"])
    assert _status_calls(update) == {"1": "active"}
    create.assert_not_called()
    assert "restored on dashboard" in results["back"]
    assert pm._config["dashboard_archived_by_bot"] == []


def test_sync_leaves_website_archived_project_archived(pm, tmp_path):
    _, update, _ = _sync(pm, tmp_path, [_rec("old", "1", "archived")], dirs=["old"])
    assert _status_calls(update) == {}


def test_sync_ignores_old_archived_record_when_an_active_one_exists(pm, tmp_path):
    records = [_rec("twin", "1", "archived"), _rec("twin", "2")]
    _, update, _ = _sync(pm, tmp_path, records, dirs=["twin"], tracked=["twin"])
    pm.archive_project_thread.assert_not_awaited()
    assert _status_calls(update) == {}


def test_archive_dashboard_project_marks_every_matching_record(pm):
    records = [_rec("p", "1"), _rec("p", "2"), _rec("other", "3")]
    update = MagicMock(return_value=True)
    with patch("core.project_manager.save_config") as save, \
         patch("core.bridgecrew_client.get_projects", return_value=records), \
         patch("core.bridgecrew_client.update_project", update):
        assert asyncio.run(pm.archive_dashboard_project("p")) is True
    assert _status_calls(update) == {"1": "archived", "2": "archived"}
    assert save.call_args.args[0]["dashboard_archived_by_bot"] == ["p"]


def test_archive_dashboard_project_reports_failure(pm):
    with patch("core.bridgecrew_client.get_projects", return_value=[_rec("p", "1")]), \
         patch("core.bridgecrew_client.update_project", return_value=False):
        assert asyncio.run(pm.archive_dashboard_project("p")) is False
