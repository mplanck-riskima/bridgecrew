"""/create-ticket: file a backlog ticket in the dashboard from a project thread."""
import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from core import bridgecrew_client, mcp_client
from core.agents import session_feature_kwargs
from core.state import load_project_state
from discord_cogs import captains_only
from discord_cogs._resolve import resolve_project

log = logging.getLogger(__name__)

MAX_TITLE = 120
MAX_DESCRIPTION = 4000


class TicketCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _reply(self, interaction: discord.Interaction, text: str, ephemeral: bool = True) -> None:
        try:
            # Replies may echo user-supplied text (the title): never ping anyone.
            await interaction.followup.send(
                text, ephemeral=ephemeral, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            log.warning("Failed to reply to /create-ticket: %s", e)

    async def _thread_feature(self, project_dir, channel_id: int) -> str:
        """The thread's open feature, or "" (never blocks filing the ticket)."""
        try:
            agent = self.bot.project_manager.get_agent_by_thread(channel_id)
            agent_id = agent.thread_id if agent is not None else None
            state = load_project_state(project_dir, agent_id)
            name = ""
            if state.get("default_session_id"):
                found = await mcp_client.get_session_feature(
                    project_dir, state["default_session_id"],
                    **await session_feature_kwargs(project_dir, agent_id))
                name = (found or {}).get("name", "")
            name = name or state.get("active_feature_name") or (agent.feature_name if agent else "") or ""
            # The dashboard rejects these: the name ends up inside an order marker
            if not name or len(name) > 100 or any(c in name for c in "[]" + chr(10) + chr(13)):
                return ""
            features = await mcp_client.get_features(project_dir)
            is_open = any(f.get("name") == name and f.get("status") != "completed" for f in features)
            return name if is_open else ""
        except Exception:
            log.warning("Could not resolve the thread's feature", exc_info=True)
            return ""

    @app_commands.command(name="create-ticket", description="Create a backlog ticket for this project")
    @app_commands.describe(
        title=f"Short ticket title (1-{MAX_TITLE} characters)",
        description=f"Optional details (up to {MAX_DESCRIPTION} characters)",
    )
    @captains_only()
    async def create_ticket(self, interaction: discord.Interaction, title: str, description: str = "") -> None:
        title = (title or "").strip()
        description = (description or "").strip()
        if not title or len(title) > MAX_TITLE:
            await interaction.response.send_message(
                f"The title must be 1-{MAX_TITLE} characters (yours was {len(title)}).", ephemeral=True)
            return
        if len(description) > MAX_DESCRIPTION:
            await interaction.response.send_message(
                f"The description must be at most {MAX_DESCRIPTION} characters (yours was {len(description)}).",
                ephemeral=True)
            return

        await interaction.response.defer()
        project, project_dir = resolve_project(self.bot.project_manager, interaction.channel)
        if project is None:
            await self._reply(interaction, "Use `/create-ticket` inside a project thread (or one of its agent threads).")
            return
        project_id = load_project_state(project_dir).get("bridgecrew_project_id")
        if not project_id:
            await self._reply(interaction, "This project isn't linked to the dashboard yet, so tickets can't be created.")
            return

        feature = await self._thread_feature(project_dir, interaction.channel.id)
        ticket = await asyncio.to_thread(
            bridgecrew_client.create_ticket,
            project_id,
            title,
            description,
            str(project.thread_id),
            interaction.user.display_name,
            *([feature] if feature else []),
        )
        if ticket is None:
            await self._reply(interaction, "Couldn't create the ticket (dashboard unreachable or rejected it). Nothing was saved.")
            return
        # A 2xx without a usable id still means the ticket was saved: omit the id.
        ticket_id = ticket.get("id") if isinstance(ticket, dict) else None
        short = str(ticket_id or "")[:8]
        id_part = f" `{short}`" if short else ""
        await self._reply(interaction, f"🎫 Ticket{id_part} created: {title} (backlog)", ephemeral=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TicketCog(bot))
