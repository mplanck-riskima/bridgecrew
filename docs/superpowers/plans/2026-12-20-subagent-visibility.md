# Sub-agent Visibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show Claude CLI sub-agents in Discord as one live-edited panel per run, with heavy agents escalated to their own auto-archived thread.

**Architecture:** `claude_runner._parse_line` stops dropping `tool_use`/`tool_result` and `parent_tool_use_id`, emitting `agent_start` / `agent_progress` / `agent_end` `StreamEvent`s. A new `core/agent_panel.py` holds per-run agent state, renders one Discord message, throttles edits, and reposts it at the bottom. Escalation to threads lives in the same module behind config thresholds.

**Tech Stack:** Python 3, discord.py, pytest (+ asyncio fakes in `tests/bot/fakes`), Claude CLI stream-json.

**Spec:** `docs/superpowers/specs/2026-12-20-subagent-visibility-design.md`

## Global Constraints

- Main-agent text streaming and the `result` footer behave exactly as today.
- Discord messages ≤ 1900 chars (`CHAR_LIMIT` in `core/discord_streamer.py`); all sends/edits go through `discord_retry`.
- Panel repost at most once per 20 s; panel edit throttle ≥ 1 s.
- Escalation defaults: runtime ≥ 120 s, tool calls ≥ 25, or background agent. Archive duration 60 minutes. All configurable (env vars `SUBAGENT_THREAD_SECS`, `SUBAGENT_THREAD_TOOLS`).
- Reuse thread creation style from `discord_cogs/agents.py:202` (`parent.create_thread(name=..., type=discord.ChannelType.public_thread)`).

## Review Focus

- Sub-agent text events (`parent_tool_use_id` set) must never be appended to main response text.
- An agent that starts but never ends (run cancelled/crashed) is marked `❌ interrupted` when the run ends.
- 30+ agents in one run: panel stays ≤ 1900 chars (finished agents collapse, overflow shows `… and N more`).
- Thread creation fails (permissions/HTTP error): agent stays in the panel, no crash.
- Two agents sharing the same description get distinct panel lines (keyed by tool_use id).

---

### Task 1: Capture a real sub-agent stream as a fixture

**Files:**
- Create: `scripts/capture_stream.py`
- Create: `tests/fixtures/subagent_stream.jsonl`
- Modify: `docs/superpowers/specs/2026-12-20-subagent-visibility-design.md` (append "Observed event shapes")

**Interfaces:**
- Produces: `tests/fixtures/subagent_stream.jsonl` — raw stream-json lines from a run that spawns two parallel foreground agents and one `run_in_background` agent. Later tasks load it with `tests/fixtures` helper `load_stream(name) -> list[dict]` (defined in Task 2 conftest).

- [ ] **Step 1: Write `scripts/capture_stream.py`** — runs `claude -p --verbose --output-format stream-json --dangerously-skip-permissions <prompt>` in a temp dir via `subprocess`, writes stdout lines to the path given as argv[1].
- [ ] **Step 2: Run it** with prompt: "Use the Agent tool to spawn two agents in parallel (each lists files in the current dir), then spawn a third with run_in_background=true that waits 5 seconds. Report when all finish." Output to `tests/fixtures/subagent_stream.jsonl`.
- [ ] **Step 3: Inspect and record.** In the spec, append which JSON keys identify: the Agent tool_use block (name, id, input.description/subagent_type/run_in_background), sub-agent events (`parent_tool_use_id`), the matching `tool_result`, and any background-completion events (`system` subtype, task notifications). Strip anything sensitive (paths with usernames) from the fixture.
- [ ] **Step 4: Commit** `git add scripts/capture_stream.py tests/fixtures/subagent_stream.jsonl docs/superpowers/specs/2026-12-20-subagent-visibility-design.md && git commit -m "test: capture sub-agent stream-json fixture"`

> Tasks 2–4 use the event keys recorded in Step 3. If observed shapes differ from the assumptions below (tool name `Agent`/`Task`, `parent_tool_use_id` on sub-agent events), adjust the parser, not the tests' intent.

### Task 2: Parse sub-agent events

**Files:**
- Modify: `models/session.py` (StreamEvent), `core/claude_runner.py:385-403` (`_parse_line`)
- Create: `tests/bot/test_subagent_parsing.py`, `tests/bot/conftest.py` addition `load_stream(name)`

**Interfaces:**
- Produces: `StreamEvent` gains `agent_id: str | None = None` (the Agent tool_use id), `agent_name: str | None = None`, `tool_name: str | None = None`, `background: bool = False`. New `type` values: `"agent_start"` (content = description), `"agent_progress"` (tool_name = latest tool used by that agent), `"agent_end"` (content = result excerpt ≤ 300 chars; `type="agent_end"`, `is_error` conveyed as `content` prefixed `ERROR: `).
- Produces: sub-agent assistant text (events with `parent_tool_use_id`) yields **no** `text` event.

- [ ] **Step 1: Write failing tests** in `test_subagent_parsing.py` against the fixture: `test_agent_tool_use_emits_agent_start` (agent_id set, content non-empty), `test_subagent_tool_use_emits_progress_with_parent_id`, `test_agent_tool_result_emits_agent_end`, `test_subagent_text_not_emitted_as_main_text` (no `text` event from lines with `parent_tool_use_id`), `test_background_flag_set_from_run_in_background`, `test_main_text_unchanged` (existing assistant text still yields text events).
- [ ] **Step 2: Run** `pytest tests/bot/test_subagent_parsing.py -v` — expect FAIL.
- [ ] **Step 3: Implement** the new `StreamEvent` fields and extend `_parse_line` to scan `tool_use` / `tool_result` blocks and honor `parent_tool_use_id`. Keep per-run bookkeeping stateless (a set of known agent tool_use ids passed or held on the runner per run) so `tool_result` for non-Agent tools is ignored.
- [ ] **Step 4: Run** the new tests plus `pytest tests/bot -q` — expect PASS, no regressions.
- [ ] **Step 5: Commit** `feat(runner): emit agent_start/progress/end stream events`

### Task 3: Agent panel

**Files:**
- Create: `core/agent_panel.py`, `tests/bot/test_agent_panel.py`
- Modify: `discord_cogs/claude_prompt.py:811-841` (event loop) and the run's `finally`/result path to freeze the panel

**Interfaces:**
- Consumes: Task 2 events.
- Produces:
  - `class AgentPanel: __init__(self, channel: discord.abc.Messageable, clock: Callable[[], float] = time.monotonic)`
  - `async def handle(self, event: StreamEvent) -> None` — updates state for `agent_start|agent_progress|agent_end`; ignores other types.
  - `def render(self) -> str` — ≤ 1900 chars; header `🧩 Sub-agents (N running, M done)`; lines `⏳ name  tool  m:ss` / `✅ name  done · K tools · Ns` / `❌ name  failed|interrupted`.
  - `async def tick(self, messages_since_post: int) -> None` — throttled edit (≥ 1 s), repost (delete + send) when `messages_since_post ≥ REPOST_AFTER_MESSAGES` (default 5) and ≥ 20 s since last repost.
  - `async def freeze(self) -> None` — marks still-running agents `❌ interrupted`, writes the final summary, stops editing.
  - `AgentPanel.agents: dict[str, AgentState]` keyed by `agent_id`.

- [ ] **Step 1: Write failing tests** with a fake channel and fake clock: `test_render_running_and_done_lines`, `test_two_agents_same_description_get_separate_lines`, `test_render_caps_at_1900_with_overflow_line` (40 agents), `test_edit_throttled_to_one_per_second`, `test_repost_when_buried_and_20s_elapsed`, `test_repost_not_more_than_every_20s`, `test_freeze_marks_unfinished_interrupted`, `test_no_panel_message_created_without_agents`.
- [ ] **Step 2: Run** `pytest tests/bot/test_agent_panel.py -v` — expect FAIL.
- [ ] **Step 3: Implement `AgentPanel`** per the interface. Create the Discord message lazily on first `agent_start`. Use `discord_retry` for send/edit/delete. Finished agents render as one compact line; when the full render would exceed 1900 chars, drop oldest finished lines and append `… and N more`.
- [ ] **Step 4: Wire into `claude_prompt.py`**: create `AgentPanel(channel)` beside the streamer; route `agent_*` events to `panel.handle`; call `panel.tick(...)` from the existing `tick_loop` (count messages posted by the streamer since the panel's last post — add a `message_count` attribute to `DiscordStreamer` incremented on each new message send); call `panel.freeze()` in every exit path (result, cancelled, error).
- [ ] **Step 5: Run** `pytest tests/bot -q` — expect PASS.
- [ ] **Step 6: Commit** `feat(discord): live sub-agent panel`

### Task 4: Thread escalation and cleanup

**Files:**
- Modify: `core/agent_panel.py`, `tests/bot/test_agent_panel.py`

**Interfaces:**
- Consumes: Task 3 `AgentPanel`, `AgentState`.
- Produces:
  - `AgentState.thread: discord.Thread | None`, `AgentState.tool_count: int`, `AgentState.started_at: float`.
  - `async def _maybe_escalate(self, state: AgentState) -> None` — creates a thread when `state.background` or elapsed ≥ `SUBAGENT_THREAD_SECS` (120) or `tool_count ≥ SUBAGENT_THREAD_TOOLS` (25). Thread created from `channel.parent` (or `channel` if it has no parent) with name `f"subagent: {name}"[:100]`, `auto_archive_duration=60`. Failure is logged and swallowed.
  - After escalation, `agent_progress` events append `tool_name` lines to the thread; the panel line shows the thread mention.
  - On `agent_end` for an escalated agent: post result excerpt in the thread, then `await thread.edit(archived=True)`.

- [ ] **Step 1: Write failing tests**: `test_escalates_after_time_threshold`, `test_escalates_after_tool_threshold`, `test_background_escalates_immediately`, `test_thread_create_failure_keeps_agent_in_panel`, `test_escalated_line_links_thread`, `test_end_posts_result_then_archives_thread`, `test_short_agent_never_gets_thread`.
- [ ] **Step 2: Run** `pytest tests/bot/test_agent_panel.py -v` — expect FAIL on new tests.
- [ ] **Step 3: Implement** escalation checks in `handle`/`tick` using the injected clock, thresholds read from env with the defaults above.
- [ ] **Step 4: Run** `pytest tests/bot -q` — expect PASS.
- [ ] **Step 5: Manual verification** in a real project thread: run a prompt that spawns three agents (one background); confirm the panel updates, stays near the bottom, a thread appears for the background agent, and archives when it finishes.
- [ ] **Step 6: Document** — add a `features/subagent-visibility.md` summary and a one-line entry in `CLAUDE.md` Features; commit `feat(discord): thread escalation for heavy sub-agents`.
