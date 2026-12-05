import json
import logging
import re
from pathlib import Path

from core.state import load_project_state, state_path, update_project_state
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


def sync_agent_record(state: dict, **fields) -> None:
    """Mirror fields (feature_name, session_id) into the agent record of an agent state dict.

    For use inside an update_project_state(..., agent_id=...) callback. No-op for
    project state (no "agent" key).
    """
    record = state.get("agent")
    if isinstance(record, dict):
        record.update(fields)


PROJECT_THREAD_LABEL = "the project thread"


def other_scope_sessions(project_dir: Path, agent_id: int | None) -> list[str]:
    """Live session ids of the bot scopes OTHER than the caller, for feature-mcp's
    keep_active_sessions opt-in (features they hold are not auto-suspended).

    agent_id: the calling agent's thread id, or None for the project thread. Includes the
    default_session_id of every other active agent, plus the project thread's when the
    caller is an agent - never the caller's own (previous or current) session, so the
    caller's own previous feature is still suspended on a switch. Empty for plain projects.
    """
    sids: list[str] = []
    for agent in load_agents(project_dir):
        if agent.status != "active" or agent.thread_id == agent_id:
            continue
        sid = load_project_state(project_dir, agent.thread_id).get("default_session_id")
        if sid and sid not in sids:
            sids.append(sid)
    if agent_id is not None:
        sid = load_project_state(project_dir).get("default_session_id")
        if sid and sid not in sids:
            sids.append(sid)
    return sids


def keep_sessions_kwargs(project_dir: Path, agent_id: int | None) -> dict:
    """{"keep_active_sessions": [...]} for mcp_client start/resume/register calls, or {} when
    there is nothing to keep (plain projects: calls stay exactly as before)."""
    sids = other_scope_sessions(project_dir, agent_id)
    return {"keep_active_sessions": sids} if sids else {}


async def feature_holders(
    project_dir: Path,
    exclude_agent_id: int | None = None,
) -> dict[str, str]:
    """Map feature name -> human label of who holds it ("agent <name>" / "the project thread").

    feature-mcp only exposes session ids per feature (no owner), so ownership is derived:
    - an active agent holds its record's feature_name, and any feature with a live
      (status "active") feature-mcp session equal to its default_session_id/session_id;
    - the project thread holds the project state's active_feature_name, and any feature
      with a live session equal to the project's default_session_id.
    Live sessions nobody in the bot owns (e.g. CLI sessions, stale locks) are ignored.
    exclude_agent_id: skip that agent (the caller asking on its own behalf).
    """
    from core.mcp_client import get_features

    holders: dict[str, str] = {}
    session_owner: dict[str, str] = {}

    for agent in load_agents(project_dir):
        if agent.status != "active" or agent.thread_id == exclude_agent_id:
            continue
        label = f"agent {agent.name}"
        if agent.feature_name:
            holders.setdefault(agent.feature_name, label)
        agent_state = load_project_state(project_dir, agent.thread_id)
        for sid in (agent_state.get("default_session_id"), agent.session_id):
            if sid:
                session_owner.setdefault(sid, label)

    project_state = load_project_state(project_dir)
    if project_state.get("active_feature_name"):
        holders.setdefault(project_state["active_feature_name"], PROJECT_THREAD_LABEL)
    if project_state.get("default_session_id"):
        session_owner.setdefault(project_state["default_session_id"], PROJECT_THREAD_LABEL)

    if session_owner:
        for feat in await get_features(project_dir):
            name = feat.get("name")
            if not name or name in holders:
                continue
            for sess in feat.get("sessions", []):
                owner = session_owner.get(sess.get("session_id"))
                if owner and sess.get("status") == "active":
                    holders[name] = owner
                    break
    return holders


async def agent_held_features(project_dir: Path) -> set[str]:
    """Names of the features held by the project's active agents (see feature_holders).

    Project-thread "any active feature" fallbacks must skip these. Empty (and no
    feature-mcp call) when the project has no active agents.
    """
    if not any(a.status == "active" for a in load_agents(project_dir)):
        return set()
    return {name for name, who in (await feature_holders(project_dir)).items()
            if who != PROJECT_THREAD_LABEL}


async def session_feature_kwargs(project_dir: Path, agent_id: int | None) -> dict:
    """Extra kwargs for mcp_client.get_session_feature by scope: agents never use the
    "any active feature" fallback; the project thread's fallback skips agents' features.
    {} for plain projects (call unchanged)."""
    if agent_id is not None:
        return {"fallback": False}
    held = await agent_held_features(project_dir)
    return {"exclude_from_fallback": held} if held else {}


async def holder_of_feature(
    project_dir: Path,
    feature_name: str,
    exclude_agent_id: int | None = None,
) -> str | None:
    """Return who currently holds feature_name ("agent <name>", "the project thread"), or None."""
    return (await feature_holders(project_dir, exclude_agent_id)).get(feature_name)


async def agent_feature_refusal(project_dir: Path, feature_name: str, agent: Agent | None) -> str | None:
    """For an agent taking feature_name: a refusal message naming the current holder, else None.

    Project-thread callers (agent None) are never refused - their behavior is unchanged.
    """
    if agent is None or not feature_name:
        return None
    holder = await holder_of_feature(project_dir, feature_name, exclude_agent_id=agent.thread_id)
    if holder is None:
        return None
    return (
        f"Feature **`{feature_name}`** is already held by {holder}. "
        f"An agent can't take over a feature another session is working on - "
        f"pick another feature or finish it there first."
    )
