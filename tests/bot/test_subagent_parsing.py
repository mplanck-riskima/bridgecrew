"""Parsing of sub-agent activity from the Claude CLI stream-json fixture."""
from core.claude_runner import ClaudeRunner
from tests.bot.conftest import load_stream


def _parse_all() -> list:
    runner = ClaudeRunner()
    agent_ids: set[str] = set()
    events, has_text = [], False
    for data in load_stream():
        for ev in runner._parse_line(data, has_text, agent_ids=agent_ids):
            if ev.type == "text" and ev.content.strip():
                has_text = True
            events.append(ev)
    return events


def _of(events, type_):
    return [e for e in events if e.type == type_]


def test_task_started_emits_agent_start_for_each_agent():
    starts = _of(_parse_all(), "agent_start")
    assert [s.agent_name for s in starts] == [
        "Count files (agent 1)", "Count files (agent 2)", "Sleep then say done"]
    assert all(s.agent_id.startswith("toolu_") for s in starts)
    assert len({s.agent_id for s in starts}) == 3


def test_background_flag_set_only_for_background_agent():
    starts = _of(_parse_all(), "agent_start")
    assert [s.background for s in starts] == [False, False, True]


def test_task_progress_emits_progress_with_latest_tool():
    progress = _of(_parse_all(), "agent_progress")
    assert progress and all(p.tool_name == "Bash" for p in progress)
    assert all(p.tool_count == 1 for p in progress)


def test_task_notification_emits_agent_end_with_summary_and_stats():
    events = _parse_all()
    ends = _of(events, "agent_end")
    assert len(ends) == 3
    bg_id = [s.agent_id for s in _of(events, "agent_start") if s.agent_name == "Sleep then say done"][0]
    bg = [e for e in ends if e.agent_id == bg_id][0]
    assert bg.content == "done"
    assert bg.tool_count == 1
    assert bg.duration_ms == 7053
    assert not bg.content.startswith("ERROR: ")


def test_subagent_bash_task_events_are_ignored():
    # local_bash task_started/task_notification (owned_by_subagent) must not become agents
    events = _parse_all()
    assert len(_of(events, "agent_start")) == 3
    assert len(_of(events, "agent_end")) == 3


def test_subagent_text_not_emitted_as_main_text():
    texts = [e.content for e in _of(_parse_all(), "text")]
    assert "done" not in [t.strip() for t in texts]
    assert any(t.startswith("All three agents have finished") for t in texts)


def test_failed_agent_end_is_marked_error():
    runner = ClaudeRunner()
    ids = {"toolu_x"}
    ev = runner._parse_line({
        "type": "system", "subtype": "task_notification", "tool_use_id": "toolu_x",
        "status": "failed", "summary": "boom", "usage": {"tool_uses": 2, "duration_ms": 900},
    }, agent_ids=ids)[0]
    assert ev.type == "agent_end" and ev.content == "ERROR: boom"


def test_main_text_and_result_unchanged():
    events = _parse_all()
    assert len(_of(events, "result")) == 2
    assert _of(events, "text")


def test_task_progress_carries_human_description():
    progress = _of(_parse_all(), "agent_progress")
    assert any(p.content == "Running sleep 5" for p in progress)
