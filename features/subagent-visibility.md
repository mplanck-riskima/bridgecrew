# subagent-visibility

When Claude spawns sub-agents, the project thread shows one live panel instead of silence until the footer.

- **Panel.** One message per run lists each sub-agent (`⏳` running with its latest tool and elapsed time, `✅`/`❌` finished with tool count and duration). It is edited in place (at most once a second) and reposted at the bottom once five or more messages have been posted below it (at most every 20 s). When the run ends it freezes into a summary; agents that never reported are marked `interrupted`.
- **Threads for heavy agents.** A background agent, or one that has run 120 s or used 25 tools, gets its own thread (`subagent: <description>`) with a live tool log. The panel line links to it. When the agent finishes, its result is posted there and the thread is archived (1 h auto-archive). If the thread can't be created, the agent just stays in the panel. Tune with `SUBAGENT_THREAD_SECS` and `SUBAGENT_THREAD_TOOLS`.
- **Parsing.** `core/claude_runner.py` turns the CLI's `system` `task_started` / `task_progress` / `task_notification` events into `agent_start` / `agent_progress` / `agent_end` stream events. Sub-agent text (events with `parent_tool_use_id`) no longer leaks into the main response.
- **Files.** `core/agent_panel.py`, `core/claude_runner.py`, `discord_cogs/claude_prompt.py`. Design: `docs/superpowers/specs/2026-12-20-subagent-visibility-design.md`; fixture: `tests/fixtures/subagent_stream.jsonl`.
