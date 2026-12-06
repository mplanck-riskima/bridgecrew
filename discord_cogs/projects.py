import shutil
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from discord_cogs import captains_only


class ProjectsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="projects", description="List all discovered projects")
    @captains_only()
    async def projects(self, interaction: discord.Interaction) -> None:
        pm = self.bot.project_manager
        projects = pm.projects

        if not projects:
            await interaction.response.send_message("No projects found. Run `/sync-projects` to scan the workspace.")
            return

        lines = ["**Projects:**"]
        for name, project in sorted(projects.items()):
            thread_link = f"<#{project.thread_id}>" if project.thread_id else "no thread"
            # Get active feature
            project_dir = pm.get_project_dir(project)
            import json as _json
            _features_dir = project_dir / ".claude" / "features"
            feature_name = None
            if _features_dir.exists():
                for _fp in _features_dir.glob("*.json"):
                    try:
                        _fd = _json.loads(_fp.read_text(encoding="utf-8"))
                        if _fd.get("status") == "active":
                            feature_name = _fd.get("name")
                            break
                    except Exception:
                        pass
            feature_str = f" | feature: `{feature_name}`" if feature_name else ""
            lines.append(f"- **{name}** → {thread_link}{feature_str}")

        await interaction.response.send_message("\n".join(lines))

    @app_commands.command(name="sync-projects", description="Scan workspace and sync project threads")
    @captains_only()
    async def sync_projects(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        pm = self.bot.project_manager
        results = await pm.sync_projects(self.bot)

        if "error" in results:
            await interaction.followup.send(f"**Error:** {results['error']}")
            return

        if not results:
            await interaction.followup.send("No projects found in workspace.")
            return

        lines = ["**Sync results:**"]
        for name, status in sorted(results.items()):
            lines.append(f"- `{name}`: {status}")

        await interaction.followup.send("\n".join(lines))


    @captains_only()
    @app_commands.command(name="create-project", description="Create a new project directory with a CLAUDE.md and sync it")
    @app_commands.describe(
        name="Project name (used as directory name)",
        description="High-level description of what this project is about",
    )
    async def create_project(self, interaction: discord.Interaction, name: str, description: str) -> None:
        await interaction.response.defer()
        pm = self.bot.project_manager

        # Validate name (safe directory name)
        if not name.replace("-", "").replace("_", "").isalnum():
            await interaction.followup.send("Project name must be alphanumeric (hyphens and underscores allowed).")
            return

        project_dir = pm.workspace / name
        if project_dir.exists():
            await interaction.followup.send(f"Directory `{name}` already exists. Run `/sync-projects` if it needs a thread.")
            return

        # Create directory and CLAUDE.md
        project_dir.mkdir(parents=True)
        claude_md = project_dir / "CLAUDE.md"
        claude_md.write_text(f"# {name}\n\n{description}\n", encoding="utf-8")

        # Sync to create the thread
        results = await pm.sync_projects(self.bot)
        status = results.get(name, "unknown")

        # Find the thread link
        project = pm.projects.get(name)
        if project and project.thread_id:
            await interaction.followup.send(
                f"Project `{name}` created ({status}). Head over to <#{project.thread_id}> to start working on it!"
            )
        else:
            await interaction.followup.send(f"Project `{name}` created ({status}), but thread creation may have failed. Try `/sync-projects`.")


    @app_commands.command(name="archive-project", description="Move a project to .archived and remove it from the bot")
    @captains_only()
    @app_commands.describe(name="Name of the project to archive")
    async def archive_project(self, interaction: discord.Interaction, name: str) -> None:
        await interaction.response.defer()
        pm = self.bot.project_manager

        project = pm.projects.get(name)
        if not project:
            await interaction.followup.send(f"Project `{name}` not found. Run `/projects` to see available projects.")
            return

        project_dir = pm.get_project_dir(project)
        archive_root = pm.workspace / ".archived"
        dest = archive_root / name
        if project_dir.exists() and dest.exists():
            await interaction.followup.send(f"`.archived/{name}` already exists. Rename or remove it first.")
            return

        # Close the project's agents while the project folder (and its git repo, which
        # their worktrees hang off) is still in place. archive_project_thread below would
        # do it too, but only after the folder has moved.
        agent_notes = await pm.close_project_agents(self.bot, name)

        if not project_dir.exists():
            await interaction.followup.send(f"Directory for `{name}` doesn't exist — removing from tracking only.")
        else:
            archive_root.mkdir(exist_ok=True)
            shutil.move(str(project_dir), str(dest))

        # Remove from in-memory tracking and config
        from core.state import remove_project as _remove, save_config as _save
        pm._projects.pop(name, None)
        if project.thread_id and project.thread_id in pm._thread_to_project:
            del pm._thread_to_project[project.thread_id]
        _remove(pm._config, name)
        _save(pm._config)

        # Archive the Discord thread so it's out of the way
        outcome = await pm.archive_project_thread(self.bot, name, project.thread_id)
        thread_note = {
            "archived": " Thread archived and locked.",
            "already archived": " Thread was already archived.",
            "failed": " (Could not archive thread — do it manually.)",
            "not found": " (Thread not found — do it manually.)",
        }.get(outcome, "")

        dashboard_note = {
            True: " Removed from the website.",
            False: " (Website update failed — run `/sync-projects` to retry.)",
        }.get(await pm.archive_dashboard_project(name), "")

        msg = f"Project `{name}` moved to `.archived/{name}` and removed from tracking.{thread_note}{dashboard_note}"
        if agent_notes:
            msg += "\n" + "\n".join(f"- {n}" for n in agent_notes)
        await interaction.followup.send(msg)

    @archive_project.autocomplete("name")
    async def archive_project_name_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        pm = self.bot.project_manager
        return [
            app_commands.Choice(name=n, value=n)
            for n in sorted(pm.projects.keys())
            if current.lower() in n.lower()
        ][:25]


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ProjectsCog(bot))
