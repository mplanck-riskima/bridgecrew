import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path

import discord

from core.state import (
    load_config,
    save_config,
    get_projects,
    set_project,
    remove_project as remove_project_from_config,
    load_project_state,
    update_project_state,
)
from core.agents import load_agents, save_agent
from core.worktree import repair_hint
from models.agent import Agent
from models.project import Project

log = logging.getLogger(__name__)

# config.json key: names whose dashboard record the bot archived itself. Only these are
# restored when the folder returns; a project archived on the website stays archived.
BOT_ARCHIVED_KEY = "dashboard_archived_by_bot"


class ProjectManager:
    def __init__(self, workspace_dir: str, guild_id: int, channel_id: int) -> None:
        self.workspace = Path(workspace_dir)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self._config = load_config()
        self._projects = get_projects(self._config)
        # Reverse mapping: thread_id -> project name
        self._thread_to_project: dict[int, str] = {
            p.thread_id: name for name, p in self._projects.items() if p.thread_id
        }
        # Active agents: thread_id -> Agent
        self._thread_to_agent: dict[int, Agent] = {}

    @property
    def projects(self) -> dict[str, Project]:
        return dict(self._projects)

    def get_project_by_thread(self, thread_id: int) -> Project | None:
        name = self._thread_to_project.get(thread_id)
        if name:
            return self._projects.get(name)
        agent = self._thread_to_agent.get(thread_id)
        if agent:
            return self._projects.get(agent.project)
        return None

    def get_agent_by_thread(self, thread_id: int) -> Agent | None:
        return self._thread_to_agent.get(thread_id)

    def register_agent(self, agent: Agent) -> None:
        self._thread_to_agent[agent.thread_id] = agent

    def unregister_agent(self, thread_id: int) -> None:
        """Forget an agent in memory without touching its file (spawn rollback)."""
        self._thread_to_agent.pop(thread_id, None)

    def close_agent_record(self, thread_id: int) -> None:
        agent = self._thread_to_agent.pop(thread_id, None)
        if agent is None:
            return
        agent.status = "closed"
        project_dir = self.workspace / agent.project
        # A vanished project's folder must not be recreated just to record the closure.
        if project_dir.is_dir():
            save_agent(project_dir, agent)

    def agents_for_project(self, name: str) -> list[Agent]:
        return [a for a in self._thread_to_agent.values() if a.project == name]

    def load_agents_from_disk(self) -> list[Agent]:
        """Register active agents from disk; close those whose cwd is gone."""
        loaded: list[Agent] = []
        for name in list(self._projects):
            project_dir = self.workspace / name
            for agent in load_agents(project_dir):
                if agent.status != "active":
                    continue
                if agent.thread_id in self._thread_to_agent:
                    continue  # already registered: keep the live Agent object (e.g. on /sync-projects)
                if not Path(agent.cwd).exists():
                    agent.status = "closed"
                    save_agent(project_dir, agent)
                    continue
                self.register_agent(agent)
                loaded.append(agent)
        return loaded

    async def _close_agents_with_missing_threads(self, bot: discord.Client) -> None:
        for agent in list(self._thread_to_agent.values()):
            thread = bot.get_channel(agent.thread_id)
            if thread is None:
                try:
                    thread = await bot.fetch_channel(agent.thread_id)
                except discord.NotFound:
                    thread = None
                except discord.HTTPException as e:
                    log.warning("Failed to fetch agent thread %s: %s", agent.thread_id, e)
                    continue
            if thread is None:
                log.info("Agent thread %s missing; closing agent %s", agent.thread_id, agent.name)
                self.close_agent_record(agent.thread_id)

    async def close_project_agents(self, bot: discord.Client, project_name: str) -> list[str]:
        """Close every active agent of a project (project archive cascade). Never raises.

        Uses AgentCog.close_agent (looked up on bot.cogs, so this module imports no cogs)
        with project_archived=True: a dirty worktree is left in place but the agent is
        still closed. Without that cog only the records are closed. Returns one note per
        agent whose worktree was kept (path + branch).
        """
        agents = [a for a in self.agents_for_project(project_name) if a.status == "active"]
        if not agents:
            return []
        cogs = getattr(bot, "cogs", None)
        # discord.py exposes bot.cogs as a read-only mapping proxy, not a dict.
        agent_cog = cogs.get("AgentCog") if isinstance(cogs, Mapping) else None
        close_agent = getattr(agent_cog, "close_agent", None)
        notes: list[str] = []
        for agent in agents:
            outcome = None
            if close_agent is not None:
                try:
                    outcome = await close_agent(agent, project_archived=True)
                except Exception:
                    log.exception("Closing agent %s of archived project %s failed", agent.name, project_name)
            # Whatever happened above, the project is going away: the agent must not stay active.
            self.close_agent_record(agent.thread_id)
            if outcome == "kept-dirty" and agent.worktree:
                notes.append(
                    f"Agent `{agent.name}`: worktree kept at `{agent.worktree}` (branch `{agent.branch}`) "
                    f"because it has uncommitted changes. {repair_hint(project_name, agent.worktree)}"
                )
        return notes

    async def archive_project_thread(self, bot: discord.Client, project_name: str, thread_id: int | None) -> str:
        """Close the project's agents, post a closing note, then archive and lock its thread.

        Never raises. Returns a short status: "archived", "already archived",
        "not found", "no thread", or "failed".
        """
        agent_notes = await self.close_project_agents(bot, project_name)
        for note in agent_notes:
            log.info("Archiving %s: %s", project_name, note)
        if not thread_id:
            return "no thread"
        thread = bot.get_channel(thread_id)
        if thread is None:
            try:
                thread = await bot.fetch_channel(thread_id)
            except discord.NotFound:
                return "not found"
            except discord.HTTPException as e:
                log.warning("Failed to fetch thread %s for %s: %s", thread_id, project_name, e)
                return "failed"
        if not isinstance(thread, discord.Thread):
            return "not found"
        if thread.archived and thread.locked:
            return "already archived"
        try:
            if not thread.archived:
                note = f"Project `{project_name}` has been archived. This thread is now closed."
                if agent_notes:
                    note += "\n" + "\n".join(f"- {n}" for n in agent_notes)
                await thread.send(note)
            await thread.edit(archived=True, locked=True)
            return "archived"
        except discord.HTTPException as e:
            log.warning("Failed to archive thread %s for %s: %s", thread_id, project_name, e)
            return "failed"

    async def archive_dashboard_project(self, name: str) -> bool | None:
        """Mark the dashboard's record(s) for a project archived so the website drops it.

        Returns True if updated, False if an update failed, None if there was no active
        record (or the dashboard could not be read). Never raises.
        """
        from core import bridgecrew_client as client
        try:
            records = await asyncio.to_thread(client.get_projects)
            outcome: bool | None = None
            for record in records:
                if record.get("name", "").lower() != name.lower():
                    continue
                ok = await asyncio.to_thread(
                    client.update_project, record["project_id"], {"status": "archived"}
                )
                outcome = ok and outcome is not False
                if ok:
                    self._config[BOT_ARCHIVED_KEY] = sorted(set(self._config.get(BOT_ARCHIVED_KEY, [])) | {name})
                    save_config(self._config)
            return outcome
        except Exception as exc:
            log.warning("Failed to archive dashboard project %s: %s", name, exc)
            return False

    def get_project_dir(self, project: Project) -> Path:
        return self.workspace / project.name

    def discover_projects(self) -> list[str]:
        """List subdirectory names in workspace that look like projects."""
        if not self.workspace.exists():
            log.warning("Workspace directory does not exist: %s", self.workspace)
            return []

        projects = []
        for entry in sorted(self.workspace.iterdir()):
            if not entry.is_dir():
                continue
            # Skip hidden directories
            if entry.name.startswith(".") or entry.name.startswith("_"):
                continue
            projects.append(entry.name)
        return projects

    async def sync_projects(self, bot: discord.Client) -> dict[str, str]:
        """Scan workspace and sync threads. Returns {project_name: status}."""
        guild = bot.get_guild(self.guild_id)
        if not guild:
            return {"error": "Guild not found"}

        channel = guild.get_channel(self.channel_id)
        log.info("Looking for channel ID %s, got: %s (type: %s)", self.channel_id, channel, type(channel).__name__ if channel else "None")
        if not channel or not isinstance(channel, discord.TextChannel):
            # Try fetching from API if not in cache
            try:
                channel = await guild.fetch_channel(self.channel_id)
                log.info("Fetched channel from API: %s (type: %s)", channel, type(channel).__name__)
            except Exception as e:
                log.error("Failed to fetch channel %s: %s", self.channel_id, e)
                return {"error": f"Channel not found or not a text channel (ID: {self.channel_id})"}

        discovered = self.discover_projects()
        results: dict[str, str] = {}

        # Projects archived in the dashboard: close their threads and skip normal sync
        # (otherwise the loop below would unarchive the thread or create a duplicate project).
        from core.bridgecrew_client import get_projects as _dash_projects, update_project as _update_project
        records = _dash_projects(include_archived=True)
        active_names = {p.get("name") for p in records if p.get("status") != "archived"}
        # An old archived record must not close a project that also has a live one.
        archived_names = {p.get("name") for p in records} - active_names

        # A project the bot archived whose folder is back: reactivate its record rather
        # than creating a duplicate.
        bot_archived = set(self._config.get(BOT_ARCHIVED_KEY, []))
        restored: set[str] = set()
        for name in discovered:
            if name in archived_names and name in bot_archived:
                record = next(p for p in records if p.get("name") == name)  # newest first
                if await asyncio.to_thread(_update_project, record["project_id"], {"status": "active"}):
                    restored.add(name)
                    archived_names.discard(name)
                    self._config[BOT_ARCHIVED_KEY] = sorted(set(self._config[BOT_ARCHIVED_KEY]) - {name})

        for name in discovered:
            if name in archived_names and name in self._projects:
                outcome = await self.archive_project_thread(bot, name, self._projects[name].thread_id)
                results[name] = f"archived in dashboard (thread {outcome})"
                continue

            if name in self._projects and self._projects[name].thread_id:
                # Already tracked — verify thread still exists
                thread = guild.get_thread(self._projects[name].thread_id)
                if not thread:
                    # Cache miss — try fetching from API (handles archived threads)
                    try:
                        thread = await bot.fetch_channel(self._projects[name].thread_id)
                    except discord.NotFound:
                        thread = None
                    except discord.HTTPException as e:
                        log.warning("Failed to fetch thread %s for %s: %s", self._projects[name].thread_id, name, e)
                        thread = None

                if thread and isinstance(thread, discord.Thread):
                    # Unarchive if needed
                    if thread.archived:
                        try:
                            await thread.edit(archived=False)
                            results[name] = "unarchived"
                        except discord.HTTPException:
                            results[name] = "exists (archived)"
                    else:
                        results[name] = "exists"
                else:
                    # Thread was truly deleted — recreate
                    thread = await self._create_thread(channel, name)
                    if thread:
                        results[name] = "recreated"
                    else:
                        results[name] = "failed to recreate"
            else:
                # New project — create thread
                thread = await self._create_thread(channel, name)
                if thread:
                    results[name] = "created"
                else:
                    results[name] = "failed to create"

            # Ensure .claude-bot/state.json exists and dashboard project is linked
            project_dir = self.workspace / name
            _link_id = None
            if not load_project_state(project_dir).get("bridgecrew_project_id"):
                try:
                    from core.bridgecrew_client import get_projects as _get_projects, create_project as _create_project
                    dashboard_projects = _get_projects()
                    match = next((p for p in dashboard_projects if p.get("name") == name), None)
                    if match:
                        _link_id = match["project_id"]
                        log.info("Linked project %s to dashboard project %s", name, match["project_id"])
                    else:
                        project_id = _create_project(name)
                        if project_id:
                            _link_id = project_id
                            log.info("Created dashboard project for %s: %s", name, project_id)
                except Exception as exc:
                    log.warning("Failed to link dashboard project for %s: %s", name, exc)

            def _apply_link(s: dict, _id=_link_id) -> None:
                if _id and not s.get("bridgecrew_project_id"):
                    s["bridgecrew_project_id"] = _id
            # Locked read-modify-write (also ensures state.json exists)
            state = update_project_state(project_dir, _apply_link)

            # Keep the dashboard's thread id current: ticket work is dispatched to it.
            # `thread` is None when (re)creation failed; the tracked id is then stale.
            if thread and name not in archived_names and state.get("bridgecrew_project_id"):
                try:
                    await asyncio.to_thread(
                        _update_project,
                        state["bridgecrew_project_id"],
                        {"discord_channel_id": str(thread.id)},
                    )
                except Exception as exc:
                    log.warning("Failed to update dashboard thread id for %s: %s", name, exc)

            # Sync features from local feature-mcp JSON store → dashboard
            if state.get("bridgecrew_project_id"):
                feature_results = self._sync_dashboard_features(name, state["bridgecrew_project_id"], project_dir)
                if feature_results:
                    results[name] = results.get(name, "exists") + f" ({feature_results})"

        # Check for removed projects
        for name in list(self._projects.keys()):
            if name not in discovered:
                project = self._projects.pop(name)
                # Only close the thread if the workspace itself is reachable; an
                # unmounted drive must not archive every project's thread.
                if self.workspace.exists():
                    outcome = await self.archive_project_thread(bot, name, project.thread_id)
                else:
                    outcome = "left open (workspace unreachable)"
                if project.thread_id and project.thread_id in self._thread_to_project:
                    del self._thread_to_project[project.thread_id]
                self._config = remove_project_from_config(self._config, name)
                results[name] = f"removed (directory missing, thread {outcome})"
                log.info("Removed project %s from tracking — directory not found", name)

        for name in restored:
            results[name] = f"{results.get(name, 'exists')}, restored on dashboard"

        # Drop dashboard projects that no longer have a folder. An empty or unreachable
        # workspace (unmounted drive, wrong path) must not archive everything.
        if discovered:
            folders = {n.lower() for n in discovered}
            missing = {
                p["name"] for p in _dash_projects()
                if p.get("name") and p["name"].lower() not in folders
            }
            for name in sorted(missing):
                ok = await self.archive_dashboard_project(name)
                if ok is None:
                    continue
                note = "archived on dashboard" if ok else "dashboard update failed"
                results[name] = f"{results[name]}, {note}" if name in results else f"{note} (no folder)"

        self.load_agents_from_disk()
        await self._close_agents_with_missing_threads(bot)

        save_config(self._config)
        return results

    def _sync_dashboard_features(self, project_name: str, project_id: str, project_dir: Path) -> str:
        """
        Read feature JSON files from disk and ensure each is represented in the dashboard.
        Creates missing features and updates status for completed ones.
        Returns a short summary string (e.g. "2 created, 1 updated").
        """
        import json as _json
        from core.bridgecrew_client import (
            get_features_for_project as _get_features,
            report_feature_started as _start,
            report_feature_completed as _complete,
        )

        features_dir = project_dir / ".claude" / "features"
        if not features_dir.exists():
            return ""

        local_features: list[dict] = []
        for p in sorted(features_dir.glob("*.json")):
            try:
                data = _json.loads(p.read_text(encoding="utf-8"))
                if data:
                    local_features.append(data)
            except Exception:
                continue

        if not local_features:
            return ""

        try:
            dashboard_features = _get_features(project_id)
        except Exception as exc:
            log.warning("_sync_dashboard_features: failed to fetch dashboard features for %s: %s", project_name, exc)
            return ""

        # Index dashboard features by name (lowered) for quick lookup
        dash_by_name: dict[str, dict] = {f.get("name", "").lower(): f for f in dashboard_features}

        created = updated = 0
        for feat in local_features:
            feat_name: str = feat.get("name", "")
            feat_status: str = feat.get("status", "active")
            if not feat_name:
                continue

            dash_feat = dash_by_name.get(feat_name.lower())

            if dash_feat is None:
                # Feature not in dashboard — create it
                session_id = ""
                for sess in feat.get("sessions", []):
                    if sess.get("session_id"):
                        session_id = sess["session_id"]
                        break
                composite_id = f"{project_name}:{feat_name}"
                new_id = _start(
                    project_id=project_id,
                    feature_name=feat_name,
                    session_id=session_id,
                    feature_id=composite_id,
                )
                if new_id and feat_status == "completed":
                    _complete(
                        feature_id=new_id,
                        summary=feat.get("summary", ""),
                        total_cost_usd=feat.get("total_cost_usd", 0.0),
                        total_input_tokens=feat.get("total_input_tokens", 0),
                        total_output_tokens=feat.get("total_output_tokens", 0),
                    )
                    updated += 1
                elif new_id:
                    created += 1
                log.info("_sync_dashboard_features: created feature %s/%s", project_name, feat_name)
            elif feat_status == "completed" and dash_feat.get("status") != "completed":
                # Feature exists but dashboard doesn't know it completed yet
                dash_id = dash_feat.get("feature_id") or dash_feat.get("_id") or dash_feat.get("id", "")
                if dash_id:
                    _complete(
                        feature_id=dash_id,
                        summary=feat.get("summary", ""),
                        total_cost_usd=feat.get("total_cost_usd", 0.0),
                        total_input_tokens=feat.get("total_input_tokens", 0),
                        total_output_tokens=feat.get("total_output_tokens", 0),
                    )
                    updated += 1
                    log.info("_sync_dashboard_features: marked completed %s/%s", project_name, feat_name)

        parts = []
        if created:
            parts.append(f"{created} feature{'s' if created != 1 else ''} created")
        if updated:
            parts.append(f"{updated} feature{'s' if updated != 1 else ''} updated")
        return ", ".join(parts)

    async def _create_thread(
        self, channel: discord.TextChannel, name: str
    ) -> discord.Thread | None:
        try:
            thread = await channel.create_thread(
                name=f"project: {name}",
                type=discord.ChannelType.public_thread,
            )
            project = Project(name=name, thread_id=thread.id)
            self._projects[name] = project
            self._thread_to_project[thread.id] = name
            self._config = set_project(self._config, project)
            await thread.send(f"**Project `{name}` linked.** Use @mention to send prompts to Claude.")
            return thread
        except discord.HTTPException as e:
            log.error("Failed to create thread for project %s: %s", name, e)
            return None
