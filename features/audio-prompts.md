# audio-prompts

**Started:** 2026-12-21  
**Completed:** 2026-12-24  
**Cost:** $1.9175

## Summary

Improves how bridgecrew handles prompts and agents. (1) Voice messages get an immediate 🎙️ reaction on receipt (removed once the transcript posts), since transcription only starts when the prompt reaches the front of the queue. (2) /close-agent is now queued like other ops: a new `close_agent` QueuedFeatureOp (`enqueue_close_agent` in discord_cogs/claude_prompt.py) runs after work already queued ahead of it, and AgentCog.close_agent discards prompts queued behind it; the command replies 'queued' or 'closing' and the outcome is posted in the thread. /kill-agents and the project-archive cascade still close immediately. (3) Project threads with no active feature and no dashboard default now fall back to the 'Bugs & Fixes' feature (FALLBACK_FEATURE_NAME) with a notice instead of showing the picker that cancelled the prompt on timeout; agent threads keep the picker so they never silently share a feature. (4) New 'Long-running processes' section in core/system_prompt.py (interactive and scheduled prompts) instructing agents to launch servers/watchers/tunnels fully detached (Start-Process/DETACHED_PROCESS on Windows, setsid nohup on POSIX), do one bounded health check, and report URL/PID/log, never as tracked or run_in_background children. Key files: discord_cogs/claude_prompt.py, discord_cogs/agents.py, core/system_prompt.py; tests in tests/bot/test_close_agent.py, test_agent_features.py, test_system_prompt_long_running.py. Needs a bot restart to take effect (system prompt cache is rewritten at startup).
