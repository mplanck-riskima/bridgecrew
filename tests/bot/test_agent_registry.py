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
