"""Tests for core.state project state storage."""
import json
from pathlib import Path

import pytest

from core.state import load_project_state, save_project_state, load_config, save_config


class TestProjectState:
    def test_load_missing_returns_default(self, tmp_path):
        state = load_project_state(tmp_path)
        assert state == {"history": []}

    def test_save_and_load(self, tmp_path):
        state = {"history": [], "default_session_id": "abc123"}
        save_project_state(tmp_path, state)
        loaded = load_project_state(tmp_path)
        assert loaded["default_session_id"] == "abc123"

    def test_save_creates_directory(self, tmp_path):
        project_dir = tmp_path / "myproject"
        project_dir.mkdir()
        state = {"history": [{"user": "u1", "prompt_summary": "hello"}]}
        save_project_state(project_dir, state)
        loaded = load_project_state(project_dir)
        assert loaded["history"][0]["user"] == "u1"


class TestAgentState:
    def test_agent_state_is_separate_file(self, tmp_path):
        from core.state import state_path
        save_project_state(tmp_path, {"history": [], "who": "project"})
        save_project_state(tmp_path, {"history": [], "who": "agent"}, agent_id=5)
        assert (tmp_path / ".claude-bot" / "agents" / "5.json").exists()
        assert state_path(tmp_path, 5) == tmp_path / ".claude-bot" / "agents" / "5.json"
        assert state_path(tmp_path) == tmp_path / ".claude-bot" / "state.json"
        assert load_project_state(tmp_path)["who"] == "project"
        assert load_project_state(tmp_path, agent_id=5)["who"] == "agent"
        assert load_project_state(tmp_path, agent_id=6) == {"history": []}

    def test_update_project_state_applies_fn_and_returns(self, tmp_path):
        from core.state import update_project_state

        def fn(s):
            s["x"] = 1

        result = update_project_state(tmp_path, fn)
        assert result["x"] == 1
        assert load_project_state(tmp_path)["x"] == 1
        result = update_project_state(tmp_path, fn, agent_id=3)
        assert load_project_state(tmp_path, agent_id=3)["x"] == 1

    def test_update_project_state_serializes_threads(self, tmp_path):
        import threading
        from core.state import update_project_state

        def inc(s):
            s["n"] = s.get("n", 0) + 1

        threads = [threading.Thread(target=update_project_state, args=(tmp_path, inc)) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert load_project_state(tmp_path)["n"] == 20
