# Sub-agent visibility in Discord — Design

Status: approved by the owner in conversation (2026-12-20).

## Intent and why

When a Claude session spawns sub-agents (Agent/Task tool), the Discord thread shows nothing while they work and only a footer when the run ends. The owner can't tell what was delegated, what is running, or what came back. The CLI already emits the information we need (stream-json `tool_use` blocks and `parent_tool_use_id` on sub-agent events); `core/claude_runner.py::_parse_line` currently drops all of it.

## Goals

- Show which sub-agents were spawned, what each is doing, and what each returned.
- Keep the channel readable with several busy agents running at once.
- Heavy or long-running agents get a dedicated thread that is archived when the agent finishes.

## Non-goals / anti-goals

- No per-agent message cards that pile up and scroll away.
- Do not stream every sub-agent token into the main channel.
- Do not change how main-agent text streams or how the result footer is computed.

## Constraints

- Discord rate limits (the streamer already has 429 retry/logging); panel edits and reposts must be throttled.
- Bot already creates threads for `/spawn-agent`; reuse that thread-creation code and permissions.
- Exact event shapes for background agents are unverified, so capturing a real stream comes first.

## Approaches considered

1. Spawn/finish one-liners only: cheap, but no live view.
2. A live-edited card per sub-agent: live, but cards scroll away and interleave.
3. A thread per sub-agent: full visibility, but noisy for short agents.

**Chosen (owner-approved): one panel per run plus escalation.** A single edited message lists every sub-agent (status, latest tool, elapsed). Heavy agents escalate to a thread. Finished agents collapse to one line, and the panel freezes into a final summary.

## Design

1. **Capture.** Record a real stream-json session that spawns parallel and background agents; save it as a test fixture. Confirm event shapes.
2. **Parse.** Extend `_parse_line` to emit new `StreamEvent` types: `agent_start` (tool_use id, name, description), `agent_progress` (tool_use id, latest tool name), `agent_end` (tool_use id, result excerpt, tool count, duration), keyed by `parent_tool_use_id`. Main-agent text handling is unchanged.
3. **Panel.** Per run, one Discord message listing agents (`⏳` running with latest tool and elapsed, `✅`/`❌` finished with tool count and duration). Edited in place, throttled. Reposted at the bottom (delete and resend) when more than N messages have been posted below it, at most once per ~20s. At run end it freezes into a summary that replaces the confusing footer role for sub-agents.
4. **Escalation and cleanup.** An agent gets its own thread when it passes any threshold (runtime, tool-call count, or background): defaults ~2 min, ~25 tool calls, background = true, all in config. The thread holds a live log. The panel line links to it. On finish, post a result excerpt, then archive with a 1-hour auto-archive.

## Order of work

Steps 1–3 deliver most of the value. Step 4 follows. Implement in order 1 → 4.

## Left to the builder

Message-distance N for reposting, exact panel formatting and truncation limits for the 2000-character cap, config key names, and the fixture format. Thresholds are guesses to be tuned after real runs.

## Observed event shapes (captured 2026-12-20, CLI 2.1.353)

Fixture: `tests/fixtures/subagent_stream.jsonl` (2 parallel foreground agents + 1 background agent; hook/init/thinking lines stripped).

- Agent tool is named `Agent` (`input`: `description`, `prompt`, `run_in_background`, optional `subagent_type`).
- **Preferred source — `system` events keyed by `tool_use_id` (= the Agent tool_use block id):**
  - `subtype: task_started` — `description`, `subagent_type`, `is_backgrounded`, `task_type` (`local_agent` for agents; `local_bash` for a sub-agent's own shell tasks, which carry `owned_by_subagent` and must be ignored).
  - `subtype: task_progress` — `description` (e.g. "Running sleep 5"), `last_tool_name`, `usage{total_tokens, tool_uses, duration_ms}`.
  - `subtype: task_notification` — `status` (`completed`, presumably `failed`/`stopped` otherwise), `summary` (the agent's report), `usage{tool_uses, duration_ms}`. A `local_bash` notification also appears; only ids previously seen in an agent `task_started` count.
  - `task_updated` (patch with status/end_time) and `background_tasks_changed` are redundant; ignore.
- Sub-agent `assistant`/`user` events carry `parent_tool_use_id` = the Agent tool_use id. Sub-agent text (e.g. `"done"`) arrives as a normal `assistant` text event with that field set — **today this leaks into the main response text**.
- A background agent finishing after the main turn produces a second `result` event (`result_index: 1`, `origin.kind: task-notification`). Existing handling is unchanged.
- `result.subagent_stats` = `{spawned, requested{background, foreground}}`.
- Ruling: the parser derives agent events from the `system` `task_*` events, not from `tool_use`/`tool_result` blocks (simpler, carries tool count and duration).
