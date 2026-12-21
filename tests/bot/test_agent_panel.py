"""AgentPanel: one live-edited Discord message summarizing a run's sub-agents."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.agent_panel import AgentPanel
from models.session import StreamEvent


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, secs: float) -> None:
        self.t += secs


def make_message():
    msg = MagicMock()
    msg.edit = AsyncMock()
    msg.delete = AsyncMock()
    return msg


def make_channel():
    ch = MagicMock()
    ch.sent = []

    async def _send(content=None, **kw):
        m = make_message()
        m.content = content
        ch.sent.append(m)
        return m

    ch.send = AsyncMock(side_effect=_send)
    return ch


def start(i: int, name: str | None = None, background: bool = False) -> StreamEvent:
    return StreamEvent(type="agent_start", content=name or f"agent {i}", agent_id=f"t{i}",
                       agent_name=name or f"agent {i}", background=background)


def progress(i: int, tool: str = "Bash", count: int = 1, desc: str = "") -> StreamEvent:
    return StreamEvent(type="agent_progress", agent_id=f"t{i}", tool_name=tool,
                       tool_count=count, content=desc)


def end(i: int, text: str = "ok", count: int = 3, ms: int = 31000) -> StreamEvent:
    return StreamEvent(type="agent_end", content=text, agent_id=f"t{i}", tool_count=count, duration_ms=ms)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def channel():
    return make_channel()


@pytest.fixture
def panel(channel, clock):
    return AgentPanel(channel, clock=clock)


async def test_no_panel_message_created_without_agents(panel, channel):
    await panel.handle(StreamEvent(type="text", content="hi"))
    await panel.tick(0)
    assert channel.send.await_count == 0


async def test_render_running_and_done_lines(panel, clock):
    await panel.handle(start(1, "explore-auth"))
    await panel.handle(progress(1, "Read"))
    await panel.handle(start(2, "find-callers"))
    await panel.handle(end(2, count=9, ms=31000))
    clock.advance(42)
    text = panel.render()
    assert "🧩 Sub-agents (1 running, 1 done)" in text
    assert "⏳ explore-auth · Read · 0:42" in text
    assert "✅ find-callers · done · 9 tools · 31s" in text


async def test_failed_end_renders_cross(panel):
    await panel.handle(start(1, "x"))
    await panel.handle(end(1, "ERROR: boom"))
    assert "❌ x · failed" in panel.render()


async def test_two_agents_same_description_get_separate_lines(panel):
    await panel.handle(start(1, "same"))
    await panel.handle(start(2, "same"))
    await panel.handle(end(1))
    text = panel.render()
    assert text.count("same") == 2
    assert "✅ same" in text and "⏳ same" in text


async def test_render_caps_at_1900_with_overflow_line(panel):
    for i in range(40):
        await panel.handle(start(i, f"agent-number-{i}-" + "x" * 50))
        await panel.handle(end(i))
    text = panel.render()
    assert len(text) <= 1900
    assert "… and " in text and " more" in text


async def test_first_agent_start_posts_message(panel, channel):
    await panel.handle(start(1))
    assert channel.send.await_count == 1


async def test_edit_throttled_to_one_per_three_seconds(panel, channel, clock):
    await panel.handle(start(1))
    msg = channel.sent[0]
    await panel.handle(progress(1, "Read", 1))
    await panel.tick(0)
    assert msg.edit.await_count == 1          # first change goes out
    await panel.handle(progress(1, "Grep", 2))
    clock.advance(2.0)
    await panel.tick(0)
    assert msg.edit.await_count == 1          # throttled
    clock.advance(1.1)
    await panel.tick(0)
    assert msg.edit.await_count == 2


async def test_no_edit_when_text_unchanged(panel, channel, clock):
    await panel.handle(start(1))
    await panel.handle(end(1))
    msg = channel.sent[0]
    await panel.tick(0)
    clock.advance(5)
    await panel.tick(0)
    await panel.tick(0)
    assert msg.edit.await_count <= 1


async def test_repost_when_buried_and_20s_elapsed(panel, channel, clock):
    await panel.handle(start(1))
    first = channel.sent[0]
    clock.advance(25)
    await panel.tick(5)                       # 5 new messages below the panel
    assert first.delete.await_count == 1
    assert channel.send.await_count == 2


async def test_not_buried_enough_no_repost(panel, channel, clock):
    await panel.handle(start(1))
    clock.advance(25)
    await panel.tick(3)
    assert channel.send.await_count == 1


async def test_repost_not_more_than_every_20s(panel, channel, clock):
    await panel.handle(start(1))
    clock.advance(25)
    await panel.tick(5)
    assert channel.send.await_count == 2
    clock.advance(10)
    await panel.tick(12)                      # buried again, but only 10s since repost
    assert channel.send.await_count == 2
    clock.advance(11)
    await panel.tick(12)
    assert channel.send.await_count == 3


async def test_freeze_marks_unfinished_interrupted(panel, channel):
    await panel.handle(start(1, "never-ends"))
    await panel.handle(start(2, "ends"))
    await panel.handle(end(2))
    await panel.freeze()
    text = channel.sent[0].edit.await_args.kwargs["content"]
    assert "❌ never-ends · interrupted" in text
    assert "✅ ends" in text
    await panel.handle(start(3))              # frozen: ignored
    assert channel.send.await_count == 1


async def test_freeze_without_agents_posts_nothing(panel, channel):
    await panel.freeze()
    assert channel.send.await_count == 0


# ── Task 4: thread escalation and cleanup ────────────────────────────────

import discord  # noqa: E402


def make_thread(tid: int = 77):
    t = MagicMock()
    t.id = tid
    t.mention = f"<#{tid}>"
    t.log_message = MagicMock()
    t.log_message.edit = AsyncMock()
    t.send = AsyncMock(return_value=t.log_message)
    t.edit = AsyncMock()
    return t


@pytest.fixture
def thread():
    return make_thread()


@pytest.fixture
def esc_channel(channel, thread):
    channel.parent = MagicMock()
    channel.parent.create_thread = AsyncMock(return_value=thread)
    return channel


@pytest.fixture
def esc_panel(esc_channel, clock):
    return AgentPanel(esc_channel, clock=clock, thread_secs=120, thread_tools=25)


async def test_short_agent_never_gets_thread(esc_panel, esc_channel, clock):
    await esc_panel.handle(start(1))
    await esc_panel.handle(progress(1, "Read", 3))
    clock.advance(60)
    await esc_panel.tick(0)
    await esc_panel.handle(end(1))
    assert esc_channel.parent.create_thread.await_count == 0


async def test_escalates_after_time_threshold(esc_panel, esc_channel, clock):
    await esc_panel.handle(start(1, "slow-one"))
    clock.advance(121)
    await esc_panel.tick(0)
    assert esc_channel.parent.create_thread.await_count == 1
    kw = esc_channel.parent.create_thread.await_args.kwargs
    assert kw["name"] == "subagent: slow-one"
    assert kw["auto_archive_duration"] == 60
    assert kw["type"] == discord.ChannelType.public_thread
    await esc_panel.tick(0)
    assert esc_channel.parent.create_thread.await_count == 1   # only once


async def test_escalates_after_tool_threshold(esc_panel, esc_channel):
    await esc_panel.handle(start(1))
    await esc_panel.handle(progress(1, "Read", 24))
    assert esc_channel.parent.create_thread.await_count == 0
    await esc_panel.handle(progress(1, "Read", 25))
    assert esc_channel.parent.create_thread.await_count == 1


async def test_background_escalates_immediately(esc_panel, esc_channel):
    await esc_panel.handle(start(1, "bg", background=True))
    assert esc_channel.parent.create_thread.await_count == 1


async def test_thread_create_failure_keeps_agent_in_panel(esc_panel, esc_channel, clock):
    esc_channel.parent.create_thread.side_effect = discord.HTTPException(MagicMock(status=500), "nope")
    await esc_panel.handle(start(1, "bg", background=True))
    clock.advance(200)
    await esc_panel.tick(0)
    assert esc_channel.parent.create_thread.await_count == 1   # not retried
    assert "⏳ bg" in esc_panel.render()
    await esc_panel.handle(end(1))
    assert "✅ bg" in esc_panel.render()


async def test_escalated_line_links_thread(esc_panel, thread):
    await esc_panel.handle(start(1, "bg", background=True))
    assert "<#77>" in esc_panel.render()


async def test_progress_updates_one_log_message_not_new_messages(esc_panel, thread, clock):
    await esc_panel.handle(start(1, "bg", background=True))
    assert thread.send.await_count == 1          # the header / log message
    for n in range(1, 31):
        await esc_panel.handle(progress(1, "Bash", n, f"Running step {n}"))
    clock.advance(6)
    await esc_panel.tick(0)
    assert thread.send.await_count == 1          # still only the one message
    text = thread.log_message.edit.await_args.kwargs["content"]
    assert "Running step 30" in text
    assert "Bash (#" not in text                 # descriptions, not bare tool names


async def test_log_collapses_consecutive_repeats(esc_panel, thread, clock):
    await esc_panel.handle(start(1, "bg", background=True))
    for n in range(1, 6):
        await esc_panel.handle(progress(1, "Bash", n, "Running pytest"))
    await esc_panel.handle(progress(1, "Read", 6, "Reading foo.py"))
    clock.advance(6)
    await esc_panel.tick(0)
    text = thread.log_message.edit.await_args.kwargs["content"]
    assert text.count("Running pytest") == 1 and "×5" in text
    assert "Reading foo.py" in text


async def test_log_is_a_rolling_window_within_limit(esc_panel, thread, clock):
    await esc_panel.handle(start(1, "bg", background=True))
    for n in range(1, 61):
        await esc_panel.handle(progress(1, "Bash", n, f"Running unique command number {n} " + "x" * 40))
    clock.advance(6)
    await esc_panel.tick(0)
    text = thread.log_message.edit.await_args.kwargs["content"]
    assert len(text) <= 1900
    assert "number 60" in text and "number 1 " not in text


async def test_panel_line_shows_description(esc_panel):
    await esc_panel.handle(start(1, "explore-auth"))
    await esc_panel.handle(progress(1, "Read", 1, "Reading auth/session.py"))
    assert "Reading auth/session.py" in esc_panel.render()


async def test_close_flushes_final_log_before_result(esc_panel, thread):
    await esc_panel.handle(start(1, "bg", background=True))
    await esc_panel.handle(progress(1, "Bash", 1, "Running last thing"))
    await esc_panel.handle(end(1, "the report"))
    assert "Running last thing" in thread.log_message.edit.await_args.kwargs["content"]
    assert "the report" in str(thread.send.await_args.args[0])


async def test_end_posts_result_then_archives_thread(esc_panel, thread):
    order = MagicMock()
    order.attach_mock(thread.send, "send")
    order.attach_mock(thread.edit, "edit")
    await esc_panel.handle(start(1, "bg", background=True))
    order.reset_mock()
    await esc_panel.handle(end(1, "the final report"))
    names = [c[0] for c in order.mock_calls]
    assert names == ["send", "edit"]
    assert "the final report" in str(order.mock_calls[0])
    thread.edit.assert_awaited_with(archived=True)


async def test_freeze_archives_threads_of_interrupted_agents(esc_panel, thread):
    await esc_panel.handle(start(1, "bg", background=True))
    await esc_panel.freeze()
    thread.edit.assert_awaited_with(archived=True)


# ── review fixes: panel must never break a run, and I/O must be serialized ──

import asyncio  # noqa: E402


async def test_handle_never_raises_when_discord_fails(panel, channel):
    channel.send.side_effect = RuntimeError("cannot reuse already awaited coroutine")
    await panel.handle(start(1))                       # must not raise
    await panel.handle(end(1))


async def test_tick_and_freeze_never_raise_when_edit_fails(panel, channel, clock):
    await panel.handle(start(1))
    channel.sent[0].edit.side_effect = RuntimeError("boom")
    await panel.handle(progress(1, "Read", 1))
    clock.advance(5)
    await panel.tick(0)                                # must not raise
    await panel.freeze()                               # must not raise


async def test_thread_create_unexpected_error_does_not_raise(esc_panel, esc_channel):
    esc_channel.parent.create_thread.side_effect = TypeError("forum signature")
    await esc_panel.handle(start(1, "bg", background=True))
    assert "⏳ bg" in esc_panel.render()


async def test_freeze_waits_for_inflight_repost(panel, channel, clock):
    await panel.handle(start(1, "slow"))
    gate = asyncio.Event()
    original = channel.send.side_effect

    async def _slow_send(content=None, **kw):
        await gate.wait()
        return await original(content, **kw)

    channel.send.side_effect = _slow_send
    clock.advance(25)
    tick_task = asyncio.create_task(panel.tick(5))     # starts a repost, blocks on send
    await asyncio.sleep(0)
    freeze_task = asyncio.create_task(panel.freeze())
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(tick_task, freeze_task)
    live = [m for m in channel.sent if not m.delete.await_count]
    assert len(live) == 1
    assert "interrupted" in live[0].edit.await_args.kwargs["content"]
    assert "⏳" not in live[0].edit.await_args.kwargs["content"]


async def test_end_during_thread_creation_still_archives_thread(esc_panel, esc_channel, thread, clock):
    await esc_panel.handle(start(1, "slow"))
    gate = asyncio.Event()

    async def _slow_create(**kw):
        await gate.wait()
        return thread

    esc_channel.parent.create_thread.side_effect = _slow_create
    clock.advance(130)
    tick_task = asyncio.create_task(esc_panel.tick(0))  # escalation in flight
    await asyncio.sleep(0)
    end_task = asyncio.create_task(esc_panel.handle(end(1, "report")))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(tick_task, end_task)
    thread.edit.assert_awaited_with(archived=True)


async def test_freeze_closes_threads_even_if_panel_post_failed(esc_panel, esc_channel, thread):
    esc_channel.send.side_effect = discord.HTTPException(MagicMock(status=500), "nope")
    await esc_panel.handle(start(1, "bg", background=True))
    await esc_panel.freeze()
    thread.edit.assert_awaited_with(archived=True)


async def test_tick_retries_post_when_first_post_failed(panel, channel):
    original = channel.send.side_effect
    channel.send.side_effect = discord.HTTPException(MagicMock(status=500), "nope")
    await panel.handle(start(1))
    assert not channel.sent
    channel.send.side_effect = original
    await panel.tick(0)
    assert len(channel.sent) == 1
