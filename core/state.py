import json
import os
import time
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from models.project import Project


BOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BOT_DIR / "config.json"

DEFAULT_CONFIG = {
    "projects": {},
}


def load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return dict(DEFAULT_CONFIG)


def save_config(config: dict) -> None:
    _atomic_write(CONFIG_PATH, config)


def get_projects(config: dict) -> dict[str, Project]:
    projects = {}
    for name, data in config.get("projects", {}).items():
        projects[name] = Project.from_dict(name, data)
    return projects


def set_project(config: dict, project: Project) -> dict:
    config.setdefault("projects", {})
    config["projects"][project.name] = project.to_dict()
    return config


def remove_project(config: dict, name: str) -> dict:
    config.get("projects", {}).pop(name, None)
    return config


_locks: dict[tuple[str, int | None], threading.RLock] = {}
_locks_guard = threading.Lock()


def state_path(project_dir: Path, agent_id: int | None = None) -> Path:
    base = Path(project_dir) / ".claude-bot"
    if agent_id is None:
        return base / "state.json"
    return base / "agents" / f"{agent_id}.json"


def _get_lock(project_dir: Path, agent_id: int | None) -> threading.RLock:
    key = (str(Path(project_dir).resolve()), agent_id)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.RLock()
        return lock


def load_project_state(project_dir: Path, agent_id: int | None = None) -> dict:
    path = state_path(project_dir, agent_id)
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"history": []}


def save_project_state(project_dir: Path, state: dict, agent_id: int | None = None) -> None:
    _atomic_write(state_path(project_dir, agent_id), state)


def update_project_state(
    project_dir: Path,
    fn: Callable[[dict], None],
    agent_id: int | None = None,
) -> dict:
    """Load state, apply fn (mutates in place), save, and return it, under a lock."""
    with _get_lock(project_dir, agent_id):
        state = load_project_state(project_dir, agent_id)
        fn(state)
        save_project_state(project_dir, state, agent_id)
        return state


# ── Atomic write with Windows retry ─────────────────────────────────────────

def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        # Retry with backoff for Windows file locking (WinError 5)
        for attempt in range(5):
            try:
                if path.exists():
                    os.replace(tmp_path, path)
                else:
                    os.rename(tmp_path, path)
                return
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(0.1 * (2 ** attempt))
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
