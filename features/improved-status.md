# improved-status

**Started:** 2026-12-05  
**Completed:** 2026-12-06  
**Cost:** $0.2891

## Summary

## improved-status

Reworked `/status` to report real Claude quota instead of locally estimated token counts.

**What it does**
- The "Claude Quota" section shows 5-hour, 7-day and 7-day Sonnet utilization as real % used, each with its reset time. A one-line local estimate (cost and request counts) follows as secondary info.
- Rate-limit data comes from two sources: `~/.claude/state/rate_limits.json` (written from the statusline) and a new `~/.claude/state/rate_limit_events.json`, which stores the latest CLI `rate_limit_event` per limit type. The events file is the only source for the Sonnet limit.

**Key files**
- `core/usage_tracker.py`: `RateLimits` gains `sonnet_pct` and per-window `*_resets_at`. Added `record_rate_limit_event`, `_to_dt` (handles ms vs s timestamps; a stale/past reset is treated as unknown) and `_event_pct` (uses `utilization`, or derives it from tokensLimit/Remaining).
- `core/claude_runner.py`: persists each `rate_limit_event` as it streams.
- `discord_cogs/claude_prompt.py`: merges into `rate_limits.json` per key instead of overwriting, so partial updates don't wipe other windows.
- `discord_cogs/status.py`: new quota layout using `fmt_reset`.

**Test-suite fixes made along the way (committed separately)**
- Aligned stale feature-mcp, dashboard and e2e tests with auto-registering projects, suspend-on-switch, and required auth (401) via a new `anon_client` fixture.
- Test scratch dirs are now dot-prefixed, and `FeatureStore` no longer persists dot-prefixed projects to `projects.json`.
- Deleted the stray `M:\nonexistent`, `M:\nope` and `M:\absolutely` folders left by old tests. Their Discord threads still need `/sync-projects` to be archived.

**Notes:** the `/status` changes were uncommitted when this feature was completed. A restart of the feature-mcp server is needed for the hidden-project filter to take effect.
