import json
import logging
import re
from pathlib import Path

from core.state import state_path, update_project_state
from models.agent import Agent

log = logging.getLogger(__name__)


def sanitize_agent_name(raw: str) -> str:
    name = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    if not name:
        raise ValueError(f"Invalid agent name: {raw!r}")
    return name


def save_agent(project_dir: Path, agent: Agent) -> None:
    update_project_state(
        project_dir,
        lambda s: s.__setitem__("agent", agent.to_dict()),
        agent_id=agent.thread_id,
    )


def load_agents(project_dir: Path) -> list[Agent]:
    agents_dir = Path(project_dir) / ".claude-bot" / "agents"
    if not agents_dir.is_dir():
        return []
    agents = []
    for path in sorted(agents_dir.glob("*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or "agent" not in data:
                continue
            agents.append(Agent.from_dict(data["agent"]))
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("Skipping corrupt agent file %s: %s", path, e)
    return agents


def delete_agent_file(project_dir: Path, thread_id: int) -> None:
    state_path(project_dir, thread_id).unlink(missing_ok=True)
