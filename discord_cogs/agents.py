"""Agent threads: /spawn-agent, /close-agent and /list-agents."""
import asyncio
import logging
from pathlib import Path
from typing import Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands

from core.agents import (
    agent_feature_refusal, delete_agent_file, holder_of_feature, sanitize_agent_name, save_agent,
)
from core.state import load_project_state, update_project_state
from core.worktree import (
    WorktreeError,
    branch_exists,
    branch_has_new_commits,
    create_worktree,
    current_branch,
    delete_branch,
    is_dirty,
    is_valid_base,
    remove_worktree,
    repair_hint,
)
from discord_cogs import captains_only
from discord_cogs._resolve import resolve_project
from discord_cogs.features import _list_feature_dicts, feature_autocomplete_choices
from models.agent import Agent

log = logging.getLogger(__name__)

_NOT_IN_PROJECT = "Use `/spawn-agent` inside a project thread (or one of its agent threads)."


class AgentCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # project name -> lock serializing spawns in that project (validate..register is atomic)
        self._spawn_locks: dict[str, asyncio.Lock] = {}
        # agent thread id -> lock serializing closes (feature-complete hook vs /close-agent)
        self._close_locks: dict[int, asyncio.Lock] = {}

    # ── helpers ────────────────────────────────────────────────────────────────

    async def _reply(self, interaction: discord.Interaction, text: str) -> None:
        """Reply ephemerally; spawn() always defers first, so this is a followup."""
        try:
            await interaction.followup.send(text, ephemeral=True)
        except discord.HTTPException as e:
            log.warning("Failed to reply to agent command: %s", e)

    def _resolve_project(self, channel):
        """(project, project_dir) for a project thread or one of its agent threads, else (None, None)."""
        return resolve_project(self.bot.project_manager, channel)

    async def _project_thread(self, project, fallback):
        """The project's own thread (links go there even when spawned from an agent thread)."""
        if fallback is not None and getattr(fallback, "id", None) == project.thread_id:
            return fallback
        thread = self.bot.get_channel(project.thread_id) if project.thread_id else None
        if thread is None and project.thread_id:
            try:
                thread = await self.bot.fetch_channel(project.thread_id)
            except discord.HTTPException as e:
                log.warning("Could not fetch project thread %s: %s", project.thread_id, e)
        return thread or fallback

    @staticmethod
    async def _live_session_holding(project_dir: Path, feature_name: str) -> str | None:
        """Session id of a live feature-mcp session on feature_name, else None.

        Called after agent_feature_refusal, which already names bot-owned holders; any live
        session left (e.g. a CLI session) would make the agent's background registration
        refuse, so spawn refuses up front instead.
        """
        from core.mcp_client import get_features
        for feat in await get_features(project_dir):
            if feat.get("name") != feature_name:
                continue
            for sess in feat.get("sessions", []) or []:
                if sess.get("status") == "active" and sess.get("session_id"):
                    return str(sess["session_id"])
        return None

    @staticmethod
    def _undo_worktree(project_dir: Path, path: Path, branch: str) -> None:
        """Remove a worktree this spawn created, then its (new, empty) branch."""
        remove_worktree(project_dir, path)
        delete_branch(project_dir, branch)

    @staticmethod
    def _drop_queue(prompt_cog, thread_id: int) -> None:
        worker = getattr(prompt_cog, "_workers", {}).pop(thread_id, None)
        if worker is not None and not worker.done():
            worker.cancel()
        getattr(prompt_cog, "_queues", {}).pop(thread_id, None)

    # ── /spawn-agent ───────────────────────────────────────────────────────────

    async def spawn(
        self,
        interaction: discord.Interaction,
        name: str,
        feature: str | None,
        worktree: bool,
        base_branch: str | None,
    ) -> Agent | None:
        """Create an agent: sibling thread, optional worktree, agent file, feature start/resume.

        Validation failures create nothing. Any failure after the first side effect rolls back
        the earlier steps in reverse order and is reported to the user.
        """
        # Git / feature-mcp calls below may take a moment; keep the interaction alive.
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
        except discord.HTTPException as e:
            log.warning("Failed to defer /spawn-agent: %s", e)

        channel = interaction.channel
        project, project_dir = self._resolve_project(channel)
        if project is None:
            await self._reply(interaction, _NOT_IN_PROJECT)
            return None
        try:
            agent_name = sanitize_agent_name(name)
        except ValueError:
            await self._reply(interaction, f"Invalid agent name `{name}`: use letters, digits or dashes.")
            return None

        # Serialize spawns per project: validation reads agent files / feature-mcp, so two
        # concurrent spawns (same name or same feature) must not both pass it before either
        # has written its agent file.
        lock = self._spawn_locks.setdefault(project.name, asyncio.Lock())
        async with lock:
            return await self._spawn(interaction, channel, project, project_dir, agent_name,
                                     feature, worktree, base_branch)

    async def _spawn(self, interaction, channel, project, project_dir: Path, agent_name: str,
                     feature: str | None, worktree: bool, base_branch: str | None) -> Agent | None:
        pm = self.bot.project_manager

        # ── validate (no side effects) ──
        if any(a.name == agent_name and a.status == "active" for a in pm.agents_for_project(project.name)):
            await self._reply(interaction, f"An active agent named `{agent_name}` already exists in "
                                           f"`{project.name}`. Pick another name or close it first.")
            return None

        feature_name = (feature or "").strip() or agent_name
        provisional = Agent(thread_id=0, project=project.name, name=agent_name,
                            feature_name=feature_name, cwd=str(project_dir))
        refusal = await agent_feature_refusal(project_dir, feature_name, provisional)
        if refusal:
            await self._reply(interaction, refusal)
            return None
        live = await self._live_session_holding(project_dir, feature_name)
        if live:
            await self._reply(
                interaction,
                f"Feature **`{feature_name}`** has a live session not owned by this bot (session "
                f"`{live[:12]}`, e.g. a CLI session). An agent can't take it over - finish or "
                f"abandon that session first (`/abandon-feature-sessions`), or pick another feature.",
            )
            return None
        exists = any(f.get("name") == feature_name for f in _list_feature_dicts(project_dir))
        action = "resume" if exists else "start"

        base = None
        branch_name = f"agent/{agent_name}"
        if worktree:
            try:
                base = (base_branch or "").strip() or await asyncio.to_thread(current_branch, project_dir)
            except WorktreeError as e:
                await self._reply(interaction, f"Can't create a worktree: `{project.name}` is not a usable "
                                               f"git repository ({e}).")
                return None
            if not await asyncio.to_thread(is_valid_base, project_dir, base):
                await self._reply(interaction, f"Base branch `{base}` is not a valid branch or commit in "
                                               f"`{project.name}`.")
                return None
            if await asyncio.to_thread(branch_exists, project_dir, branch_name):
                await self._reply(interaction, f"Branch `{branch_name}` already exists. Pick another agent "
                                               f"name, or delete that branch first.")
                return None

        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog is None:
            await self._reply(interaction, "The prompt runner is not loaded; can't start the agent.")
            return None

        project_thread = await self._project_thread(project, channel)
        parent = getattr(project_thread, "parent", None) or getattr(channel, "parent", None)
        if parent is None:
            await self._reply(interaction, "Can't find the channel that holds the project thread.")
            return None

        # ── side effects, each with an undo step ──
        undo: list[tuple[str, Callable[[], Awaitable | None]]] = []
        step = "creating the agent thread"
        try:
            thread = await parent.create_thread(
                name=f"agent: {project.name} / {agent_name}"[:100],
                type=discord.ChannelType.public_thread,
            )
            undo.append(("delete thread", thread.delete))

            wt_path: Path | None = None
            branch: str | None = None
            if worktree:
                step = f"creating worktree on branch `{branch_name}` from `{base}`"
                wt_path, branch = await asyncio.to_thread(
                    create_worktree, project_dir, project.name, agent_name, base)
                undo.append(("remove worktree", lambda p=wt_path, b=branch: asyncio.to_thread(
                    self._undo_worktree, project_dir, p, b)))

            step = "writing the agent file"
            agent = Agent(
                thread_id=thread.id,
                project=project.name,
                name=agent_name,
                feature_name=feature_name,
                cwd=str(wt_path) if wt_path else str(project_dir),
                worktree=str(wt_path) if wt_path else None,
                branch=branch,
                base_branch=base,
            )
            undo.append(("delete agent file", lambda: delete_agent_file(project_dir, agent.thread_id)))
            save_agent(project_dir, agent)
            preferred_model = load_project_state(project_dir).get("preferred_model")
            if preferred_model:
                update_project_state(project_dir, lambda s: s.__setitem__("preferred_model", preferred_model),
                                     agent_id=agent.thread_id)
            pm.register_agent(agent)
            undo.append(("unregister agent", lambda: pm.unregister_agent(agent.thread_id)))

            step = "posting the welcome message"
            where = (f"git worktree `{wt_path}` (branch `{branch}` from `{base}`)" if wt_path
                     else f"the main checkout `{project_dir}` (shared with the project thread)")
            proj_link = project_thread.mention if project_thread is not None else f"`{project.name}`"
            await thread.send(
                f"**Agent `{agent_name}`** of project {proj_link}.\n"
                f"- Feature: `{feature_name}` ({'resuming' if exists else 'starting'})\n"
                f"- Working in {where}\n"
                f"@mention me here to send prompts. Use `/close-agent` in this thread when done."
            )
            if project_thread is not None:
                step = "linking the agent thread in the project thread"
                link_msg = await project_thread.send(
                    f"Spawned agent **`{agent_name}`** in {thread.mention} "
                    f"(feature `{feature_name}`" + (f", branch `{branch}`" if branch else "") + ")."
                )
                if link_msg is not None and hasattr(link_msg, "delete"):
                    undo.append(("delete link message", link_msg.delete))

            step = f"{'resuming' if exists else 'starting'} feature `{feature_name}`"
            undo.append(("clear agent queue", lambda: self._drop_queue(prompt_cog, thread.id)))
            await prompt_cog.enqueue_feature_init(thread, project_dir, feature_name, action, agent=agent,
                                                  spawn=True)
        except asyncio.CancelledError:
            # Cancelled mid-spawn (e.g. shutdown): still undo what was created, then propagate.
            log.warning("/spawn-agent %s cancelled while %s; rolling back", agent_name, step)
            await self._rollback(undo)
            raise
        except Exception as e:
            log.exception("/spawn-agent %s failed while %s", agent_name, step)
            failed = await self._rollback(undo)
            msg = f"Failed to spawn agent `{agent_name}` while {step}: {e}"
            if failed:
                msg += "\nRollback incomplete: " + "; ".join(failed)
            else:
                msg += "\nEverything created so far was rolled back."
            await self._reply(interaction, msg)
            return None

        await self._reply(interaction, f"Spawned agent `{agent_name}` in {thread.mention}.")
        return agent

    @staticmethod
    async def _rollback(undo: list) -> list[str]:
        """Run undo steps in reverse order; return descriptions of the ones that failed."""
        failed = []
        for label, fn in reversed(undo):
            try:
                result = fn()
                if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
                    await result
            except Exception as e:  # keep rolling back the rest
                log.warning("Spawn rollback step '%s' failed: %s", label, e)
                failed.append(f"{label} ({e})")
        return failed

    @app_commands.command(name="spawn-agent", description="Spawn a concurrent agent in its own thread")
    @app_commands.describe(
        name="Agent name (letters, digits, dashes)",
        feature="Feature for the agent (type to search; default: a new feature named after the agent)",
        worktree="Give the agent its own git worktree (safe for parallel edits)",
        base_branch="Base branch for the worktree (default: branch checked out in the project)",
    )
    @captains_only()
    async def spawn_agent(
        self,
        interaction: discord.Interaction,
        name: str,
        feature: str | None = None,
        worktree: bool = False,
        base_branch: str | None = None,
    ) -> None:
        await self.spawn(interaction, name, feature, worktree, base_branch)

    # ── closing ────────────────────────────────────────────────────────────────

    async def _stop_agent_work(self, thread_id: int) -> None:
        """Cancel the agent's Claude process, cancel its queued items, stop its worker."""
        try:
            self.bot.claude_runner.cancel(thread_id)
        except Exception as e:
            log.warning("Cancelling Claude run for agent thread %s failed: %s", thread_id, e)
        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog is None:
            return
        queue = getattr(prompt_cog, "_queues", {}).pop(thread_id, None)
        while queue is not None and not queue.empty():  # same as /clear-work
            try:
                queue.get_nowait().cancelled = True
            except asyncio.QueueEmpty:
                break
        getattr(prompt_cog, "_current_items", {}).pop(thread_id, None)
        getattr(prompt_cog, "_system_run_labels", {}).pop(thread_id, None)
        worker = getattr(prompt_cog, "_workers", {}).pop(thread_id, None)
        # The feature-complete hook runs close_agent in its own task, but never cancel the
        # task we are running in (it would abort this close half-way).
        if worker is not None and not worker.done() and worker is not asyncio.current_task():
            worker.cancel()
            # Let it unwind (stream cleanup, process exit) before touching the worktree.
            await asyncio.wait({worker}, timeout=10)

    async def _agent_thread(self, thread_id: int):
        thread = self.bot.get_channel(thread_id)
        if thread is None:
            try:
                thread = await self.bot.fetch_channel(thread_id)
            except discord.HTTPException as e:
                log.warning("Could not fetch agent thread %s: %s", thread_id, e)
        return thread

    @staticmethod
    async def _post(thread, text: str) -> None:
        if thread is None:
            return
        try:
            await thread.send(text)
        except discord.HTTPException as e:
            log.warning("Failed to post in agent thread %s: %s", getattr(thread, "id", "?"), e)

    @staticmethod
    async def _release_feature_lock(agent: Agent, project_dir: Path) -> str | None:
        """After closing: abandon the agent's feature-mcp sessions on its (uncompleted) feature.

        Without this the feature stays locked by the closed agent's dead session. Skipped
        when the feature is completed or unknown, or now held by another bot scope.
        Returns a line for the close message, or None.
        """
        name = agent.feature_name
        if not name:
            return None
        feat = next((f for f in _list_feature_dicts(project_dir) if f.get("name") == name), None)
        if feat is None or feat.get("status") == "completed":
            return None
        try:
            if await holder_of_feature(project_dir, name, exclude_agent_id=agent.thread_id):
                return None
            from core import mcp_client
            count = await mcp_client.abandon_feature_sessions(project_dir, name)
        except Exception as e:  # never fail a close over this
            log.warning("Releasing feature %s of agent %s failed: %s", name, agent.name, e)
            count = None
        if count is None:
            return (f"Feature `{name}` was not completed; its session lock could not be released - "
                    f"run `/abandon-feature-sessions` in the project thread before resuming it.")
        return (f"Feature `{name}` was not completed (left {feat.get('status', 'as is')}); this agent's "
                f"feature-mcp session lock was released so it can be resumed elsewhere.")

    async def spawn_init_failed(self, agent: Agent, feature_name: str) -> None:
        """The feature start/resume queued by /spawn-agent failed (refused, conflict, feature-mcp
        error; the reason was posted in the agent thread): roll the new agent back.

        Closes it (stops work, removes its clean worktree, archives the thread, closes the
        record) without touching feature-mcp locks (it never held one), deletes the agent
        branch this spawn created if it has no new commits, and says why in the project thread.
        """
        pm = self.bot.project_manager
        project_dir = pm.workspace / agent.project
        result = await self.close_agent(agent, release_feature=False)
        notes = []
        if agent.branch:
            branch_gone = False
            if result == "closed" and not (agent.worktree and Path(agent.worktree).exists()):
                try:
                    if not await asyncio.to_thread(branch_has_new_commits, project_dir, agent.branch,
                                                   agent.base_branch or ""):
                        await asyncio.to_thread(delete_branch, project_dir, agent.branch)
                        branch_gone = True
                except WorktreeError as e:
                    log.warning("Keeping branch %s of rolled-back agent %s: %s", agent.branch, agent.name, e)
            notes.append(f"branch `{agent.branch}` deleted" if branch_gone
                         else f"branch `{agent.branch}` kept")
        if result != "closed":
            notes.append(f"its worktree `{agent.worktree}` was kept (uncommitted changes) - run "
                         f"`/close-agent` in the agent thread once it is clean")
        project = next((p for p in pm.projects.values() if p.name == agent.project), None)
        project_thread = await self._project_thread(project, None) if project is not None else None
        await self._post(
            project_thread,
            f"**Agent `{agent.name}` was rolled back:** starting feature `{feature_name}` failed "
            f"(see <#{agent.thread_id}> for the reason). The agent was closed"
            + (f"; {'; '.join(notes)}." if notes else "."),
        )

    async def close_agent(self, agent: Agent, *, project_archived: bool = False,
                          release_feature: bool = True) -> str:
        """Close an agent: stop its work, remove its clean worktree, archive its thread.

        Returns "closed", or "kept-dirty" when its worktree has uncommitted changes (or
        could not be checked) and was left in place. Normally a kept-dirty agent stays
        active with its thread open and a note giving the worktree path and branch;
        re-running finishes the job. With project_archived (the project is being
        archived), the dirty worktree is still kept but the agent is closed anyway.
        The agent's branch is always kept. Its feature is never completed, but when it is
        not completed the agent's feature-mcp session lock on it is released (abandoned),
        so the feature can be resumed elsewhere.
        Idempotent and serialized per agent: a second (concurrent) call returns "closed".
        """
        lock = self._close_locks.setdefault(agent.thread_id, asyncio.Lock())
        async with lock:
            return await self._close_agent(agent, project_archived, release_feature)

    async def _close_agent(self, agent: Agent, project_archived: bool, release_feature: bool = True) -> str:
        pm = self.bot.project_manager
        current = pm.get_agent_by_thread(agent.thread_id)
        if current is None or current.status != "active":
            return "closed"  # already closed (e.g. by the other of /close-agent + feature-complete)
        agent = current

        await self._stop_agent_work(agent.thread_id)
        thread = await self._agent_thread(agent.thread_id)

        kept_reason: str | None = None
        if agent.worktree:
            wt = Path(agent.worktree)
            project_dir = pm.workspace / agent.project
            if wt.is_dir():
                try:
                    if await asyncio.to_thread(is_dirty, wt):
                        kept_reason = "it has uncommitted changes"
                    else:
                        await asyncio.to_thread(remove_worktree, project_dir, wt)
                except WorktreeError as e:
                    # remove_worktree re-checks dirtiness; any git failure keeps the folder.
                    log.warning("Keeping worktree %s of agent %s: %s", wt, agent.name, e)
                    kept_reason = f"it could not be checked or removed ({e})"

        if kept_reason and not project_archived:
            await self._post(
                thread,
                f"**Agent `{agent.name}` was not closed:** its worktree `{agent.worktree}` "
                f"(branch `{agent.branch}`) was kept because {kept_reason}.\n"
                f"Commit or discard the changes there, then run `/close-agent` again to finish. "
                f"This thread stays open until then.",
            )
            return "kept-dirty"

        pm.close_agent_record(agent.thread_id)
        feature_note = (await self._release_feature_lock(agent, pm.workspace / agent.project)
                        if release_feature else None)

        lines = [f"**Agent `{agent.name}` closed.**"]
        if project_archived:
            lines[0] = f"**Agent `{agent.name}` closed** because project `{agent.project}` was archived."
        if agent.branch:
            lines.append(f"Its work is on branch `{agent.branch}` (kept). The bot never merges - "
                         f"merge `{agent.branch}` yourself when ready.")
        if kept_reason:
            lines.append(f"The worktree `{agent.worktree}` was left in place because {kept_reason}.")
            if project_archived:
                lines.append(repair_hint(agent.project, agent.worktree))
        elif agent.worktree:
            lines.append(f"Worktree `{agent.worktree}` removed.")
        if feature_note:
            lines.append(feature_note)
        lines.append("This thread is now archived.")
        await self._post(thread, "\n".join(lines))

        if thread is not None and not (getattr(thread, "archived", False) and getattr(thread, "locked", False)):
            try:
                await thread.edit(archived=True, locked=True)
            except discord.HTTPException as e:
                log.warning("Failed to archive agent thread %s: %s", agent.thread_id, e)
        return "kept-dirty" if kept_reason else "closed"

    @app_commands.command(name="close-agent", description="Close this agent: stop it, clean up its worktree, archive the thread")
    @captains_only()
    async def close_agent_cmd(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        agent = (self.bot.project_manager.get_agent_by_thread(channel.id)
                 if isinstance(channel, discord.Thread) else None)
        if agent is None or agent.status != "active":
            await interaction.response.send_message(
                "Use `/close-agent` inside an active agent thread.", ephemeral=True)
            return
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
        except discord.HTTPException as e:
            log.warning("Failed to defer /close-agent: %s", e)
        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        if prompt_cog is None:  # no queue available: close right away
            try:
                result = await self.close_agent(agent)
            except Exception as e:
                log.exception("/close-agent %s failed", agent.name)
                await self._reply(interaction, f"Failed to close agent `{agent.name}`: {e}")
                return
            await self._reply(interaction, f"Agent `{agent.name}` kept open: its worktree has uncommitted "
                                           f"changes (see the note in this thread)."
                              if result == "kept-dirty" else f"Agent `{agent.name}` closed.")
            return
        # Queued like any other op: runs after the work ahead of it, discards what is behind it.
        # The outcome (closed / kept-dirty) is posted in the thread by close_agent itself.
        try:
            queued = await prompt_cog.enqueue_close_agent(channel, agent)
        except Exception as e:
            log.exception("/close-agent %s failed to queue", agent.name)
            await self._reply(interaction, f"Failed to close agent `{agent.name}`: {e}")
            return
        await self._reply(interaction, (f"Closing agent `{agent.name}` is queued behind the current work; "
                                        f"prompts queued after it will be discarded.")
                          if queued else f"Closing agent `{agent.name}`…")

    @app_commands.command(name="kill-agents", description="Close and archive every active agent of this project")
    @captains_only()
    async def kill_agents(self, interaction: discord.Interaction) -> None:
        project, _ = self._resolve_project(interaction.channel)
        if project is None:
            await interaction.response.send_message(
                "Use `/kill-agents` inside a project thread (or one of its agent threads).", ephemeral=True)
            return
        agents = sorted((a for a in self.bot.project_manager.agents_for_project(project.name)
                         if a.status == "active"), key=lambda a: a.created_at)
        if not agents:
            await interaction.response.send_message(
                f"No active agents in `{project.name}`.", ephemeral=True)
            return
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
        except discord.HTTPException as e:
            log.warning("Failed to defer /kill-agents: %s", e)

        closed, kept, failed = [], [], []
        for agent in agents:
            try:
                result = await self.close_agent(agent)
            except Exception as e:
                log.exception("/kill-agents: closing %s failed", agent.name)
                failed.append(f"`{agent.name}` ({e})")
                continue
            (kept if result == "kept-dirty" else closed).append(f"`{agent.name}`")

        lines = [f"Closed {len(closed)} of {len(agents)} agents in `{project.name}`"
                 + (f": {', '.join(closed)}." if closed else ".")]
        if kept:
            lines.append(f"Kept open (worktree has uncommitted changes; commit or discard, then re-run): "
                         f"{', '.join(kept)}.")
        if failed:
            lines.append(f"Failed: {', '.join(failed)}.")
        await self._reply(interaction, "\n".join(lines))

    # ── /list-agents ───────────────────────────────────────────────────────────

    def _activity(self, thread_id: int) -> str:
        """"busy" or "idle" for an agent thread, plus how many prompts are waiting."""
        prompt_cog = self.bot.cogs.get("ClaudePromptCog")
        worker = getattr(prompt_cog, "_workers", {}).get(thread_id)
        state = "busy" if worker is not None and not worker.done() else "idle"
        queue = getattr(prompt_cog, "_queues", {}).get(thread_id)
        # asyncio.Queue has no public iteration; same access pattern as /list-queue
        waiting = sum(not item.cancelled for item in queue._queue) if queue is not None else 0
        return f"{state}, {waiting} queued" if waiting else state

    @app_commands.command(name="list-agents", description="List this project's active agent threads")
    @captains_only()
    async def list_agents(self, interaction: discord.Interaction) -> None:
        project, _ = self._resolve_project(interaction.channel)
        if project is None:
            await interaction.response.send_message(
                "Use `/list-agents` inside a project thread (or one of its agent threads).", ephemeral=True)
            return
        agents = sorted(self.bot.project_manager.agents_for_project(project.name),
                        key=lambda a: a.created_at)
        if not agents:
            await interaction.response.send_message(
                f"No active agents in `{project.name}`. Start one with `/spawn-agent`.", ephemeral=True)
            return

        messages = [f"**Active agents in `{project.name}` ({len(agents)}):**"]
        for agent in agents:
            where = f"branch `{agent.branch}`" if agent.branch else "shared checkout"
            line = (f"- <#{agent.thread_id}> · feature `{agent.feature_name}` · {where} · "
                    f"{self._activity(agent.thread_id)}")
            if len(messages[-1]) + len(line) + 1 > 2000:  # Discord message limit
                messages.append(line)
            else:
                messages[-1] += "\n" + line
        await interaction.response.send_message(messages[0], ephemeral=True)
        for message in messages[1:]:
            await interaction.followup.send(message, ephemeral=True)

    @spawn_agent.autocomplete("feature")
    async def spawn_agent_feature_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        project, project_dir = self._resolve_project(interaction.channel)
        if project is None:
            return []
        return feature_autocomplete_choices(project_dir, current)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AgentCog(bot))
