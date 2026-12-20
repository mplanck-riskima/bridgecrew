"""Live Discord panel summarizing the sub-agents a Claude run has spawned.

One message per run, edited in place. Each sub-agent is a single line; finished
agents collapse to one compact line. The panel is reposted at the bottom of the
channel when the main response has pushed it too far up.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

import discord

from core.discord_streamer import CHAR_LIMIT, discord_retry
from models.session import StreamEvent

log = logging.getLogger(__name__)

EDIT_MIN_SECS = 1.0            # minimum gap between panel edits
REPOST_MIN_SECS = 20.0         # minimum gap between reposts
REPOST_AFTER_MESSAGES = 5      # messages posted below the panel before it is reposted
NAME_LIMIT = 60


@dataclass
class AgentState:
    agent_id: str
    name: str
    background: bool
    started_at: float
    status: str = "running"    # running | done | failed | interrupted
    tool_name: str = ""
    tool_count: int = 0
    duration_ms: int | None = None
    result: str = ""


def _mmss(secs: float) -> str:
    secs = max(0, int(secs))
    return f"{secs // 60}:{secs % 60:02d}"


class AgentPanel:
    def __init__(self, channel: discord.abc.Messageable,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._channel = channel
        self._clock = clock
        self.agents: dict[str, AgentState] = {}
        self._message: discord.Message | None = None
        self._last_text = ""
        self._last_edit = float("-inf")
        self._last_post = 0.0
        self._post_total = 0       # streamer message count when the panel was last posted
        self._last_total = 0       # most recent streamer message count seen by tick()
        self._frozen = False

    # ── state ────────────────────────────────────────────────────────────
    async def handle(self, event: StreamEvent) -> None:
        if self._frozen or not event.type.startswith("agent_") or not event.agent_id:
            return
        now = self._clock()
        if event.type == "agent_start":
            self.agents[event.agent_id] = AgentState(
                agent_id=event.agent_id, name=event.agent_name or event.content or "agent",
                background=event.background, started_at=now)
            await self._ensure_posted()
            return
        state = self.agents.get(event.agent_id)
        if state is None:
            return
        if event.tool_count is not None:
            state.tool_count = event.tool_count
        if event.type == "agent_progress":
            if event.tool_name:
                state.tool_name = event.tool_name
        elif event.type == "agent_end":
            state.status = "failed" if event.content.startswith("ERROR: ") else "done"
            state.duration_ms = event.duration_ms
            state.result = event.content

    # ── rendering ────────────────────────────────────────────────────────
    def _line(self, a: AgentState) -> str:
        name = a.name[:NAME_LIMIT]
        if a.status == "running":
            tool = f" · {a.tool_name}" if a.tool_name else ""
            return f"⏳ {name}{tool} · {_mmss(self._clock() - a.started_at)}"
        if a.status == "interrupted":
            return f"❌ {name} · interrupted"
        secs = f" · {a.duration_ms // 1000}s" if a.duration_ms is not None else ""
        tools = f" · {a.tool_count} tools"
        if a.status == "failed":
            return f"❌ {name} · failed{tools}{secs}"
        return f"✅ {name} · done{tools}{secs}"

    def render(self) -> str:
        agents = list(self.agents.values())
        running = sum(1 for a in agents if a.status == "running")
        parts = []
        if running:
            parts.append(f"{running} running")
        if len(agents) - running:
            parts.append(f"{len(agents) - running} done")
        header = f"🧩 Sub-agents ({', '.join(parts)})"
        lines = [(a.status == "running", self._line(a)) for a in agents]
        # Drop oldest finished lines first, then oldest running, until it fits.
        drop_order = [i for i, (r, _) in enumerate(lines) if not r] + \
                     [i for i, (r, _) in enumerate(lines) if r]
        dropped: set[int] = set()

        def build() -> str:
            kept = [l for i, (_, l) in enumerate(lines) if i not in dropped]
            out = [header] + kept
            if dropped:
                out.append(f"… and {len(dropped)} more")
            return "\n".join(out)

        text = build()
        for i in drop_order:
            if len(text) <= CHAR_LIMIT:
                break
            dropped.add(i)
            text = build()
        return text

    # ── Discord I/O ──────────────────────────────────────────────────────
    async def _ensure_posted(self) -> None:
        if self._message is not None:
            return
        await self._post()

    async def _post(self) -> None:
        text = self.render()
        try:
            new = await discord_retry(self._channel.send(text))
        except discord.HTTPException as exc:
            log.warning("Agent panel send failed: %s", exc)
            return
        old, self._message = self._message, new
        self._last_text = text
        self._last_edit = float("-inf")
        self._last_post = self._clock()
        self._post_total = self._last_total
        if old is not None:
            try:
                await old.delete()
            except discord.HTTPException:
                pass

    async def _edit(self, text: str) -> None:
        if self._message is None:
            return
        try:
            await discord_retry(self._message.edit(content=text))
        except discord.HTTPException as exc:
            log.warning("Agent panel edit failed: %s", exc)
            return
        self._last_text = text
        self._last_edit = self._clock()

    async def tick(self, total_messages: int) -> None:
        """Called periodically with the streamer's total message count."""
        self._last_total = total_messages
        if self._frozen or self._message is None:
            return
        now = self._clock()
        buried = total_messages - self._post_total >= REPOST_AFTER_MESSAGES
        if buried and now - self._last_post >= REPOST_MIN_SECS:
            await self._post()
            return
        text = self.render()
        if text != self._last_text and now - self._last_edit >= EDIT_MIN_SECS:
            await self._edit(text)

    async def freeze(self) -> None:
        """Mark unfinished agents interrupted and write the final summary."""
        if self._frozen:
            return
        self._frozen = True
        if self._message is None:
            return
        for a in self.agents.values():
            if a.status == "running":
                a.status = "interrupted"
        await self._edit(self.render())
