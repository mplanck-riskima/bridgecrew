"""Live Discord panel summarizing the sub-agents a Claude run has spawned.

One message per run, edited in place. Each sub-agent is a single line; finished
agents collapse to one compact line. The panel is reposted at the bottom of the
channel when the main response has pushed it too far up.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Callable

import discord

from core.discord_streamer import CHAR_LIMIT, discord_retry
from models.session import StreamEvent

log = logging.getLogger(__name__)

EDIT_MIN_SECS = 3.0            # minimum gap between panel edits (the elapsed timer changes every second)
LOG_FLUSH_SECS = 5.0           # minimum gap between edits of an agent thread's log message
LOG_MAX_ENTRIES = 80           # distinct log lines kept per agent
LOG_LINE_LIMIT = 120           # characters kept per log line
ACTIVITY_LIMIT = 40            # characters of the latest activity shown on the panel line
REPOST_MIN_SECS = 20.0         # minimum gap between reposts
REPOST_AFTER_MESSAGES = 5      # messages posted below the panel before it is reposted
NAME_LIMIT = 60
THREAD_ARCHIVE_MINUTES = 60
# Escalation thresholds (overridable with env vars): an agent that has run this
# long, used this many tools, or is a background agent gets its own thread.
DEFAULT_THREAD_SECS = 120
DEFAULT_THREAD_TOOLS = 25


def _env_num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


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
    thread: "discord.Thread | None" = None
    escalated: bool = False   # thread creation attempted (success or failure) — never retried
    activity: str = ""        # latest human description ("Running pytest"), else the tool name
    log_entries: list[list] = field(default_factory=list)  # [text, repeat_count], oldest first
    log_dirty: bool = False
    log_message: "discord.Message | None" = None   # the one thread message edited in place
    last_log_flush: float = 0.0


def _mmss(secs: float) -> str:
    secs = max(0, int(secs))
    return f"{secs // 60}:{secs % 60:02d}"


class AgentPanel:
    def __init__(self, channel: discord.abc.Messageable,
                 clock: Callable[[], float] = time.monotonic,
                 thread_secs: float | None = None, thread_tools: int | None = None) -> None:
        self._channel = channel
        self._clock = clock
        self._thread_secs = thread_secs if thread_secs is not None else _env_num(
            "SUBAGENT_THREAD_SECS", DEFAULT_THREAD_SECS)
        self._thread_tools = thread_tools if thread_tools is not None else int(_env_num(
            "SUBAGENT_THREAD_TOOLS", DEFAULT_THREAD_TOOLS))
        self.agents: dict[str, AgentState] = {}
        self._message: discord.Message | None = None
        self._last_text = ""
        self._last_edit = float("-inf")
        self._last_post = 0.0
        self._post_total = 0       # streamer message count when the panel was last posted
        self._last_total = 0       # most recent streamer message count seen by tick()
        self._frozen = False
        # handle() (run loop), tick() (timer task) and freeze() (run end) all do
        # Discord I/O; serializing them prevents stale reposts and orphaned threads.
        self._lock = asyncio.Lock()

    # ── public API: never raises — the panel is best-effort and must not fail a run ──
    async def handle(self, event: StreamEvent) -> None:
        async with self._lock:
            try:
                await self._handle(event)
            except Exception:
                log.exception("Agent panel handle failed")

    async def tick(self, total_messages: int) -> None:
        """Called periodically with the streamer's total message count."""
        async with self._lock:
            try:
                await self._tick(total_messages)
            except Exception:
                log.exception("Agent panel tick failed")

    async def freeze(self) -> None:
        """Mark unfinished agents interrupted and write the final summary."""
        async with self._lock:
            try:
                await self._freeze()
            except Exception:
                log.exception("Agent panel freeze failed")

    # ── state ────────────────────────────────────────────────────────────
    async def _handle(self, event: StreamEvent) -> None:
        if self._frozen or not event.type.startswith("agent_") or not event.agent_id:
            return
        now = self._clock()
        if event.type == "agent_start":
            self.agents[event.agent_id] = AgentState(
                agent_id=event.agent_id, name=event.agent_name or event.content or "agent",
                background=event.background, started_at=now)
            await self._ensure_posted()
            await self._maybe_escalate(self.agents[event.agent_id])
            return
        state = self.agents.get(event.agent_id)
        if state is None:
            return
        if event.tool_count is not None:
            state.tool_count = event.tool_count
        if event.type == "agent_progress":
            if event.tool_name:
                state.tool_name = event.tool_name
            label = (event.content or event.tool_name or "").strip()
            if label:
                state.activity = label
                # Buffered and collapsed: tick() edits one thread message from this,
                # so a busy agent can't flood the thread or stall the run loop.
                if state.log_entries and state.log_entries[-1][0] == label:
                    state.log_entries[-1][1] += 1
                else:
                    state.log_entries.append([label, 1])
                    del state.log_entries[:-LOG_MAX_ENTRIES]
                state.log_dirty = True
            await self._maybe_escalate(state)
        elif event.type == "agent_end":
            state.status = "failed" if event.content.startswith("ERROR: ") else "done"
            state.duration_ms = event.duration_ms
            state.result = event.content
            await self._close_thread(state, state.result)

    # ── rendering ────────────────────────────────────────────────────────
    def _line(self, a: AgentState) -> str:
        link = f" → {a.thread.mention}" if a.thread is not None else ""
        return self._status_text(a) + link

    def _status_text(self, a: AgentState) -> str:
        name = a.name[:NAME_LIMIT]
        if a.status == "running":
            doing = a.activity or a.tool_name
            tool = f" · {doing[:ACTIVITY_LIMIT]}" if doing else ""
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
        except Exception as exc:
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
            except Exception:
                pass

    async def _edit(self, text: str) -> None:
        if self._message is None:
            return
        try:
            await discord_retry(self._message.edit(content=text))
        except Exception as exc:
            log.warning("Agent panel edit failed: %s", exc)
            return
        self._last_text = text
        self._last_edit = self._clock()

    async def _tick(self, total_messages: int) -> None:
        self._last_total = total_messages
        if self._frozen:
            return
        if self._message is None:
            if self.agents:
                await self._ensure_posted()      # an earlier post failed — try again
            if self._message is None:
                return
        for state in list(self.agents.values()):
            if state.status == "running":
                await self._maybe_escalate(state)
            await self._flush_log(state)
        now = self._clock()
        buried = total_messages - self._post_total >= REPOST_AFTER_MESSAGES
        if buried and now - self._last_post >= REPOST_MIN_SECS:
            await self._post()
            return
        text = self.render()
        if text != self._last_text and now - self._last_edit >= EDIT_MIN_SECS:
            await self._edit(text)

    async def _freeze(self) -> None:
        if self._frozen:
            return
        self._frozen = True
        for a in self.agents.values():
            if a.status == "running":
                a.status = "interrupted"
                await self._close_thread(a, "interrupted — the run ended before this agent reported")
        if self._message is not None:
            await self._edit(self.render())

    # ── thread escalation ────────────────────────────────────────────────
    def _should_escalate(self, a: AgentState) -> bool:
        return (a.background
                or self._clock() - a.started_at >= self._thread_secs
                or a.tool_count >= self._thread_tools)

    async def _maybe_escalate(self, a: AgentState) -> None:
        """Give a heavy agent its own thread. Tried at most once per agent."""
        if a.escalated or a.status != "running" or not self._should_escalate(a):
            return
        a.escalated = True   # set before awaiting: handle() and tick() run concurrently
        parent = getattr(self._channel, "parent", None) or self._channel
        try:
            a.thread = await discord_retry(parent.create_thread(
                name=f"subagent: {a.name}"[:100],
                type=discord.ChannelType.public_thread,
                auto_archive_duration=THREAD_ARCHIVE_MINUTES,
            ))
        except Exception as exc:
            log.warning("Could not create sub-agent thread for %r: %s", a.name, exc)
            return
        a.last_log_flush = self._clock()
        a.log_message = await self._thread_send(a, self._log_text(a))
        a.log_dirty = False

    async def _thread_send(self, a: AgentState, text: str):
        if a.thread is None:
            return None
        try:
            return await discord_retry(a.thread.send(text[:CHAR_LIMIT]))
        except Exception as exc:
            log.warning("Sub-agent thread send failed: %s", exc)
            return None

    def _log_text(self, a: AgentState) -> str:
        """The thread's live-log message: a header plus the most recent activity lines."""
        header = f"Live log for sub-agent **{a.name}**"
        fence = "`" * 3
        lines = []
        for text, count in a.log_entries:
            text = text.replace(fence, "'" * 3)[:LOG_LINE_LIMIT]
            lines.append(f"{text} ×{count}" if count > 1 else text)
        budget = CHAR_LIMIT - len(header) - 10     # fence + newlines
        kept: list[str] = []
        for line in reversed(lines):
            budget -= len(line) + 1
            if budget < 0:
                break
            kept.append(line)
        if not kept:
            return header
        return f"{header}\n{fence}\n" + "\n".join(reversed(kept)) + f"\n{fence}"

    async def _close_thread(self, a: AgentState, result: str) -> None:
        """Post the agent's result in its thread and archive it."""
        if a.thread is None:
            return
        await self._flush_log(a, force=True)
        await self._thread_send(a, result or "(no result)")
        try:
            await discord_retry(a.thread.edit(archived=True))
        except Exception as exc:
            log.warning("Sub-agent thread archive failed: %s", exc)

    async def _flush_log(self, a: AgentState, force: bool = False) -> None:
        """Edit the agent's single live-log message in its thread with recent activity."""
        if a.thread is None or a.log_message is None or not a.log_dirty:
            return
        now = self._clock()
        if not force and now - a.last_log_flush < LOG_FLUSH_SECS:
            return
        a.log_dirty = False
        a.last_log_flush = now
        try:
            await discord_retry(a.log_message.edit(content=self._log_text(a)))
        except Exception as exc:
            log.warning("Sub-agent log edit failed: %s", exc)
