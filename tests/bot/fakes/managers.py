"""In-memory fake implementations for bot tests."""
from __future__ import annotations

import asyncio
from pathlib import Path


class FakeProjectManager:
    def __init__(self, projects: dict | None = None, workspace: Path | None = None):
        self._projects = projects or {}  # thread_id -> project
        self._agents: dict = {}  # thread_id -> Agent (active only)
        self.workspace = workspace or Path("/tmp/test-workspace")
        self.channel_id = 123456789

    @property
    def projects(self) -> dict:
        return {p.name: p for p in self._projects.values()}

    def get_project_by_thread(self, thread_id: int):
        project = self._projects.get(thread_id)
        if project is not None:
            return project
        agent = self._agents.get(thread_id)
        if agent is not None:
            return self.projects.get(agent.project)
        return None

    def get_agent_by_thread(self, thread_id: int):
        return self._agents.get(thread_id)

    def register_agent(self, agent) -> None:
        self._agents[agent.thread_id] = agent

    def unregister_agent(self, thread_id: int) -> None:
        self._agents.pop(thread_id, None)

    def close_agent_record(self, thread_id: int) -> None:
        agent = self._agents.pop(thread_id, None)
        if agent is not None:
            agent.status = "closed"

    def agents_for_project(self, name: str) -> list:
        return [a for a in self._agents.values() if a.project == name]

    def get_project_dir(self, project) -> Path:
        return self.workspace / project.name


class FakeClaudeRunner:
    def __init__(self):
        self._busy: set[int] = set()
        self.calls: list[dict] = []
        # Events yielded by run(); callable(call_kwargs) -> list[StreamEvent] or a list.
        self.events = []
        # If set, run() waits on it after recording the call (to test concurrency).
        self.gate: asyncio.Event | None = None

    def is_busy(self, thread_id: int) -> bool:
        return thread_id in self._busy

    def cancel(self, thread_id: int) -> bool:
        if thread_id in self._busy:
            self._busy.discard(thread_id)
            return True
        return False

    def get_active_info(self, thread_id: int) -> tuple[str, float] | None:
        if thread_id in self._busy:
            return ("test prompt", 5.0)
        return None

    async def run(self, **kwargs):
        self.calls.append(kwargs)
        self._busy.add(kwargs.get("thread_id"))
        try:
            if self.gate is not None:
                await self.gate.wait()
            events = self.events(kwargs) if callable(self.events) else self.events
            for event in events:
                yield event
        finally:
            self._busy.discard(kwargs.get("thread_id"))


class FakeVoiceNotifier:
    def __init__(self):
        self.events: list[tuple] = []

    async def voice_event(self, guild, event_type: str, message: str) -> None:
        self.events.append((event_type, message))
