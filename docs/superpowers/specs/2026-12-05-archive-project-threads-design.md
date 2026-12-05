# Archive threads for archived projects — design

Date: 2026-12-05 · Feature: orders-improvements (active session feature)

## Intent
Whenever a project is archived by any route, its Discord thread should be archived and locked too, so no orphaned open threads remain.

## Goals
- All three archive routes close the project's thread.
- One shared helper owns the "close thread" behavior.

## Non-goals
- No dashboard-to-bot push (instant sync).
- No periodic background task (my call; can add later if on-demand sync proves too slow).
- No deleting threads; archive + lock only.

## Anti-goals
- Never forget a project's thread ID before its thread is closed.
- A failure closing one thread must not abort `/sync-projects` or `/archive-project`.

## Approaches considered
1. **Reconcile in `sync_projects` (chosen).** Bot queries dashboard for `archived` projects and closes their live threads. Dashboard stays Discord-unaware; not instant.
2. Dashboard pushes to a bot endpoint. Instant, but adds dashboard-to-bot coupling, auth, and a failure mode when the bot is down. Rejected.

## Design
- New `ProjectManager.archive_project_thread(bot_or_guild, thread_id, project_name)` in `core/project_manager.py`:
  gets the thread (`get_thread`, falling back to `fetch_channel`), posts "Project `X` has been archived. This thread is now closed.", then `edit(archived=True, locked=True)`. Returns a short status string; swallows `NotFound`/`HTTPException` and logs. Skips if already archived and locked.
- **Route 1 `/archive-project`** (`discord_cogs/projects.py`): replace inline thread code with the helper (same behavior and wording).
- **Route 2 folder vanished** (`sync_projects` "removed" loop): call the helper with the project's thread ID before dropping it from config; report e.g. `removed (directory missing, thread archived)`.
- **Route 3 dashboard status** (`sync_projects`): fetch dashboard projects including archived ones, and for each with `status == "archived"` that matches a bot-known thread, call the helper. Matching is by project name against the bot's tracked projects. For projects already dropped from bot tracking, the thread ID is unavailable, so this covers only still-tracked projects (limitation noted).
- Dashboard's list endpoint hides archived projects (`routers/projects.py:37`), so reconciliation needs a way to read them: add an optional `include_archived` query param (default false) and a client call in `core/bridgecrew_client.py`.
- Dashboard unreachable → log and skip route 3; routes 1 and 2 are unaffected.

## Tests
- Helper: archives and locks; handles `NotFound`; skips already-archived thread.
- `sync_projects`: vanished-directory project gets its thread closed before removal; dashboard-archived project gets its thread closed; dashboard error does not break sync.
- Dashboard: `include_archived=true` returns archived projects.

## Left to builder
Exact helper signature, status-string wording, and test file placement following existing conventions.
