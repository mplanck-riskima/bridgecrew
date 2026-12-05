# core/mcp_client.py
"""Async HTTP client for the feature-mcp server (http://localhost:8765)."""
import logging
from pathlib import Path
from urllib.parse import quote

import httpx

MCP_BASE = "http://localhost:8765"
logger = logging.getLogger(__name__)


def _encode(project_dir: Path | str) -> str:
    return quote(str(project_dir), safe="")


def _with_keep(payload: dict, keep_active_sessions: list[str] | None) -> dict:
    """Add feature-mcp's opt-in keep_active_sessions to a start/resume payload: other active
    features held by these live sessions (other bot scopes) are not auto-suspended.
    Omitted when empty, so plain-project requests are unchanged."""
    if keep_active_sessions:
        payload = {**payload, "keep_active_sessions": list(keep_active_sessions)}
    return payload


async def get_features(project_dir: Path) -> list[dict]:
    """List all features for the project."""
    url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/features"
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(url)
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            logger.warning("feature-mcp get_features failed: %s", exc)
            return []


async def get_session_feature(
    project_dir: Path,
    session_id: str,
    *,
    fallback: bool = True,
    exclude_from_fallback=(),
) -> dict | None:
    """Return the active feature for this session, or None.

    First tries to match by session_id; falls back to any feature with
    status == "active" only when the session_id is completely unknown to the
    MCP server (e.g. bot restart assigned a new session ID). If the session
    is known but completed, the feature was properly closed — no fallback.

    fallback=False disables that "any active feature" fallback (agent scope);
    exclude_from_fallback: feature names the fallback must never pick (e.g. the
    features held by a project's agents, for project-thread lookups).
    """
    features = await get_features(project_dir)
    # 1. Exact session match (active session)
    for feat in features:
        for sess in feat.get("sessions", []):
            if sess.get("session_id") == session_id and sess.get("status") == "active":
                return feat
    # 2. If session_id is known to any feature (even completed), don't fall back —
    #    the session was properly closed out.
    for feat in features:
        for sess in feat.get("sessions", []):
            if sess.get("session_id") == session_id:
                return None
    # 3. Session is completely unknown (bot restart / new session ID) —
    #    fall back to any feature that is still marked active.
    if not fallback:
        return None
    for feat in features:
        if feat.get("status") == "active" and feat.get("name") not in exclude_from_fallback:
            return feat
    return None


async def restart_server() -> None:
    """Tell the feature-mcp server to restart (POST /admin/restart)."""
    url = f"{MCP_BASE}/api/admin/restart"
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            await client.post(url)
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ReadTimeout):
            # Server exits mid-response — that's expected on restart
            pass
        except Exception as exc:
            logger.warning("feature-mcp restart failed: %s", exc)


async def complete_feature(
    project_dir: Path,
    session_id: str,
    summary: str = "",
) -> bool:
    """Mark the active feature as completed via the REST API.

    Safe to call even if Claude already called feature_complete via MCP — if the
    session has already been unregistered the server returns a non-200 status and
    we ignore it.  Returns True if the server confirmed completion.
    """
    url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/sessions/{session_id}/complete"
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.post(url, json={"summary": summary})
            return r.status_code == 200
        except Exception as exc:
            logger.warning("feature-mcp complete_feature failed: %s", exc)
            return False


async def post_cost(
    project_dir: Path,
    session_id: str,
    cost_usd: float,
    input_tokens: int,
    output_tokens: int,
) -> None:
    """Push token/cost data to the MCP server after a streaming response."""
    url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/sessions/{session_id}/cost"
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            await client.post(url, json={
                "cost_usd": cost_usd,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            })
        except Exception as exc:
            logger.warning("feature-mcp post_cost failed: %s", exc)


async def start_feature_session(
    project_dir: Path,
    session_id: str,
    feature_name: str,
    force: bool = False,
    keep_active_sessions: list[str] | None = None,
) -> bool:
    """Register a new feature session with the MCP server using the real CLI session UUID."""
    url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/features/{_encode(feature_name)}/start"
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.post(url, json=_with_keep(
                {"session_id": session_id, "force": force}, keep_active_sessions))
            if r.status_code == 200:
                body = r.json()
                return "error" not in body
            return False
        except Exception as exc:
            logger.warning("feature-mcp start_feature_session failed: %s", exc)
            return False


async def resume_feature_session(
    project_dir: Path,
    session_id: str,
    feature_name: str,
    force: bool = False,
    keep_active_sessions: list[str] | None = None,
) -> bool:
    """Register a resumed feature session with the MCP server using the real CLI session UUID."""
    url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/sessions/{session_id}/resume"
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.post(url, json=_with_keep(
                {"feature_name": feature_name, "force": force}, keep_active_sessions))
            if r.status_code == 200:
                body = r.json()
                return "error" not in body
            return False
        except Exception as exc:
            logger.warning("feature-mcp resume_feature_session failed: %s", exc)
            return False


async def register_feature_session(
    project_dir: Path,
    session_id: str,
    feature_name: str,
    action: str,
    keep_active_sessions: list[str] | None = None,
) -> dict:
    """Register a session for a feature (action "start" | "resume") without forcing, and
    return the outcome instead of a bare bool, so callers can tell a conflict apart:

    {"ok": True} on success; {"ok": False, "conflict": True, "conflicting_session_id": ...}
    when another live session holds the feature; {"ok": False, "error": "..."} otherwise
    (server error body, non-200, or unreachable server).
    start_feature_session/resume_feature_session keep their original semantics.
    keep_active_sessions: see _with_keep.
    """
    if action == "start":
        url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/features/{_encode(feature_name)}/start"
        payload = {"session_id": session_id, "force": False}
    else:
        url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/sessions/{session_id}/resume"
        payload = {"feature_name": feature_name, "force": False}
    payload = _with_keep(payload, keep_active_sessions)
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.post(url, json=payload)
        except Exception as exc:
            logger.warning("feature-mcp register_feature_session failed: %s", exc)
            return {"ok": False, "error": f"feature-mcp unreachable: {exc}"}
    if r.status_code != 200:
        return {"ok": False, "error": f"feature-mcp returned HTTP {r.status_code}"}
    try:
        body = r.json()
    except ValueError:
        return {"ok": False, "error": "feature-mcp returned a non-JSON reply"}
    if body.get("status") == "conflict":
        return {"ok": False, "conflict": True,
                "conflicting_session_id": body.get("conflicting_session_id")}
    if "error" in body:
        return {"ok": False, "error": str(body["error"])}
    return {"ok": True}


async def abandon_feature_sessions(project_dir: Path, feature_name: str) -> int | None:
    """Abandon all active sessions for a feature.
    Returns the number of sessions abandoned on success, or None on failure."""
    url = f"{MCP_BASE}/api/projects/{_encode(project_dir)}/features/{_encode(feature_name)}/abandon-sessions"
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.post(url)
            if r.status_code == 200:
                return r.json().get("abandoned_count", 0)
            return None
        except Exception as exc:
            logger.warning("feature-mcp abandon_feature_sessions failed: %s", exc)
            return None
