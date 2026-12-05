import pytest

from core.agents import sanitize_agent_name, save_agent, load_agents, delete_agent_file
from core.state import state_path, update_project_state, load_project_state
from models.agent import Agent


def _agent(tid=111, **kw):
    return Agent(thread_id=tid, project="p", name="a", feature_name="f", cwd="/x", **kw)


def test_sanitize_agent_name():
    assert sanitize_agent_name("Fix Auth/UI!") == "fix-auth-ui"
    assert sanitize_agent_name("../x") == "x"
    with pytest.raises(ValueError):
        sanitize_agent_name("!!!")


def test_save_load_roundtrip(tmp_path):
    a = _agent(worktree="/w", branch="b", base_branch="main", session_id="s")
    save_agent(tmp_path, a)
    assert load_agents(tmp_path) == [a]


def test_load_agents_skips_corrupt_file(tmp_path):
    save_agent(tmp_path, _agent(1))
    (state_path(tmp_path, 2)).write_text("{not json", encoding="utf-8")
    update_project_state(tmp_path, lambda s: s.update(x=1), agent_id=3)  # no agent key
    assert [a.thread_id for a in load_agents(tmp_path)] == [1]


def test_load_agents_no_dir(tmp_path):
    assert load_agents(tmp_path) == []


def test_agent_state_keys_preserved_on_save(tmp_path):
    update_project_state(tmp_path, lambda s: s.update(default_session_id="sess"), agent_id=111)
    save_agent(tmp_path, _agent(111))
    assert load_project_state(tmp_path, 111)["default_session_id"] == "sess"


def test_delete_agent_file(tmp_path):
    save_agent(tmp_path, _agent(111))
    delete_agent_file(tmp_path, 111)
    assert load_agents(tmp_path) == []
    delete_agent_file(tmp_path, 111)
