"""Agent threads: /spawn-agent (and, in Task 9, /close-agent)."""
import asyncio
import logging
from pathlib import Path
from typing import Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands

from core.agents import agent_feature_refusal, delete_agent_file, sanitize_agent_name, save_agent
from core.state import load_project_state, update_project_state
from core.worktree import (
    WorktreeError,
    branch_exists,
    create_worktree,
    current_branch,
    delete_branch,
    is_valid_base,
    remove_worktree,
)
from discord_cogs import captains_only
from discord_cogs.features import _list_feature_dicts, feature_autocomplete_choices
from models.agent import Agent

log = logging.getLogger(__name__)

_NOT_IN_PROJECT = "Use `/spawn-agent` inside a project thread (or one of its agent threads)."


class AgentCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # project name -> lock serializing spawns in that project (validate..register is atomic)
        self._spawn_locks: dict[str, asyncio.Lock] = {}

    # ── helpers ────────────────────────────────────────────────────────────────

    async def _reply(self, interaction: discord.Interaction, text: str) -> None:
        """Reply ephemerally; spawn() always defers first, so this is a followup."""
        try:
            await interaction.followup.send(text, ephemeral=True)
        except discord.HTTPException as e:
            log.warning("Failed to reply to /spawn-agent: %s", e)

    def _resolve_project(self, channel):
        """(project, project_dir) for a project thread or one of its agent threads, else (None, None)."""
        if not isinstance(channel, discord.Thread):
            return None, None
        pm = self.bot.project_manager
        agent = pm.get_agent_by_thread(channel.id)
        if agent is not None and agent.status != "active":
            return None, None
        project = pm.get_project_by_thread(channel.id)
        if project is None:
            return None, None
        return project, pm.get_project_dir(project)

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
            await prompt_cog.enqueue_feature_init(thread, project_dir, feature_name, action, agent=agent)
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
