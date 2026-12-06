"""Shared channel -> project resolution for cogs."""
import discord


def resolve_project(project_manager, channel):
    """(project, project_dir) for a project thread or one of its active agent threads, else (None, None)."""
    if not isinstance(channel, discord.Thread):
        return None, None
    agent = project_manager.get_agent_by_thread(channel.id)
    if agent is not None and agent.status != "active":
        return None, None
    project = project_manager.get_project_by_thread(channel.id)
    if project is None:
        return None, None
    return project, project_manager.get_project_dir(project)
