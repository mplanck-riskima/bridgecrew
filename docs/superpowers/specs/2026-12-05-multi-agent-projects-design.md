# Multi-Agent Projects Design

**Date:** 2026-12-05
**Status:** Approved by user 2026-12-05
**Feature:** `multi-agent-projects`

## Intent

Today each project has exactly one Discord thread and one Claude session. The
user wants several agents working in the same project at once, either in
different parts of the same checkout or in separate git worktrees, each with
its own Discord sub-thread so the work stays readable and independent.

## Goals

- `/spawn-agent` creates an agent: a Discord sub-thread under the project
  thread, bound to one feature, with its own Claude session, queue, working
  directory and cost counters.
- Any number of agents per project can run concurrently.
- Optional git worktree per agent (own branch, own folder).
- Existing single-thread projects behave exactly as they do today.
- Cleanly closing an agent: process stopped, queue cleared, thread archived,
  worktree folder removed (branch kept).

## Non-goals

- The bot never merges, rebases, or opens PRs. The user decides how to merge
  each branch. (Decided by the user.)
- No automatic spawning of agents from conversation. Explicit slash command only.
- No cross-agent messaging or coordination between agents.
- No change to the feature-mcp data model.

## Anti-goals

- A second thread must never overwrite the first thread's session, active
  feature, or cost data.
- Closing an agent must never silently delete uncommitted work.

## Constraints (from the current code)

- Queues, workers, and `ClaudeRunner._active` are already keyed by `thread_id`,
  so concurrent runs across threads already work at that layer.
- Everything else is project-scoped. `<project>/.claude-bot/state.json` holds a
  single `default_session_id`, `active_feature_name`, `pending_feature_op`,
  `preferred_model`, and cost state. About 38 references to these keys exist
  across the bot. `_process_prompt` in `discord_cogs/claude_prompt.py` resolves
  the feature from `default_session_id`.
- `ProjectManager._thread_to_project` maps one thread to one project.
- `ClaudeRunner._session_exists` derives Claude's session folder from the
  working directory path, so a worktree agent must resume using its worktree
  path, not the project root.
- Feature files live in the repo under `.claude/features/` and feature-mcp keys
  them by project directory. Agents must keep using the main project directory
  as the feature key, otherwise each worktree gets a diverging copy.
- feature-mcp keeps sessions as `session_id -> (project_dir, feature)`, so many
  concurrent sessions per project directory, each on a different feature, are
  already supported. It also allows one live session per feature, which gives
  free protection against two agents on the same feature.
- Discord cannot nest threads: a thread can only be created under a text
  channel. "Sub-thread" therefore means a sibling thread in the same parent
  channel as the project thread, linked to the project by naming and by the
  agent file (see Thread creation).
- Access control: only the captains role may use commands (existing behavior,
  applies to the new command).

## Approaches considered

- **A. Nest agents in the project `state.json`.** Smallest change, but all
  agents share one file and one read-modify-write cycle; needs a lock.
- **B. Per-agent state files (chosen).** `.claude-bot/agents/<thread_id>.json`;
  existing state helpers gain an optional `agent_id`. Agents cannot corrupt each
  other and the parent thread is untouched. Cost: touchpoints in
  `claude_prompt.py` must carry the agent through.
- **C. Treat each agent as a mini-project rooted at its worktree.** Reuses code
  unchanged, but breaks for agents sharing the project directory (shared state
  file) and forks the feature files per worktree.

The user chose B.

## Design

### Data model

New `models/agent.py`: `Agent` dataclass with `thread_id`, `project`, `name`,
`feature_name`, `cwd` (path Claude runs in), `worktree` (path or None),
`branch` (or None), `base_branch`, `session_id`, `created_at`, `status`
(`active` / `closed`). Persisted at
`<project_dir>/.claude-bot/agents/<thread_id>.json`, plus agent-scoped state
that today lives in `state.json` (`default_session_id`, `preferred_model`,
cost counters, `pending_feature_op`).

### State layer (`core/state.py`)

`load_project_state` / `save_project_state` gain an optional `agent_id`
argument. With `agent_id=None` they behave exactly as today. With an agent id
they read and write the agent's file. All agent-state writes use the existing
atomic write. Call sites in `claude_prompt.py`, `features.py`, and `status.py`
resolve a "scope" (project root or agent) once from the thread and pass it
through.

### Thread resolution (`core/project_manager.py`)

Add `_thread_to_agent`, loaded at startup from the agent files.
`get_project_by_thread` also resolves an agent thread to its parent project, and
a new `get_agent_by_thread` returns the agent. `on_message` and slash commands
use the agent when present: working directory comes from `agent.cwd`; feature
operations still pass the main `project_dir` to feature-mcp.

### Shared-state safety (required)

All load/modify/save of the shared project `state.json` goes through one new
helper, `update_project_state(project_dir, fn)`, which holds a per-project lock
and performs load, change and save with no `await` in between. Existing call
sites that load, `await`, then save (feature gate, `_feature_init_impl`, cost
updates, reset-context) are converted to it first, as a behavior-neutral step
with tests, before any agent code is added. Agent files are written only by that
agent's worker and use the same helper keyed by agent id.

Agent costs roll up into project and feature totals through this helper.

Key scoping (keys found in `state.json` today):

| Key | Scope |
|---|---|
| `active_feature_name` | agent (project key stays for the parent thread) |
| `default_session_id` | agent (project key stays for the parent thread) |
| `pending_feature_op` | agent (project key stays for the parent thread) |
| `preferred_model` / `model` | agent, copied from project at spawn |
| cost / usage counters, `history` | agent, rolled into project via the helper |
| `bridgecrew_project_id`, `persona_name`, `discord_channel_registered` | project only; agents read it |

Starting a new feature inside an agent thread changes that agent's feature
binding and must pass the same "refuse if another live session holds it" check
as `/spawn-agent`.

### `/spawn-agent`

Parameters: `name` (required), `feature` (optional, autocomplete like
`/resume-feature`; defaults to a new feature named after the agent; started if
it does not exist), `worktree` (bool, default false), `base_branch` (optional,
default: the branch checked out in the main project directory, even when
spawned from another agent thread). An agent always has exactly one feature.
If the chosen feature is already held by another live session (including the
parent thread), the command refuses and names the holder; it never forces. Only
valid in a project thread (or one of its agent threads, treated as the parent).

Steps: validate; create a sibling thread in the project thread's parent channel
named `agent: <project> / <name>`, and post a link to it in the project thread
(and a link back to the project thread in the agent thread); if `worktree`, run
`git worktree add <project_dir>/../.agent-worktrees/<project>-<name> -b agent/<name> <base>`
and set `cwd` to it; write the agent file; start or resume the feature in the
agent's session via the existing feature-init path (operating on the agent's
scope); post a welcome message in the sub-thread. If any step fails, roll back
earlier steps (delete thread, remove worktree) and report the failure.

### Closing an agent

`/close-agent` (in the agent thread), and automatic on feature-complete for that
agent's feature. Order: cancel the running process, clear the queue, stop the
worker, remove the worktree folder only if it has no uncommitted changes
(otherwise leave it and say so in the thread), keep the branch, mark the agent
closed, archive and lock the thread. Archiving a parent project also closes its
agents.

### Other commands inside an agent thread

`/status`, `/cancel`, `/model`, `/reset-context`, `/start-feature`,
`/complete-feature`, `/resume-feature` operate on the agent's scope when run in
an agent thread. `/list-features` shows which agent holds each feature.

### Dashboard

Out of scope for the first cut apart from not breaking: agent runs report cost
and activity against the parent project and feature as today.

### Decisions made by the designer (not discussed with the user)

- Feature files are always written to the main project directory through
  feature-mcp. The agent's Claude process is told that directory explicitly as
  `project_dir` for all `feature_*` calls. Feature files are therefore not part
  of an agent branch's commits.
- "Uncommitted changes" means `git status --porcelain` is non-empty (tracked
  edits and untracked, non-ignored files). Commits on the branch are safe and
  never block cleanup.
- If a worktree is dirty at close time, the thread is NOT archived or locked:
  it stays open with a note giving the path and branch, so the user can still
  reach it. Re-running `/close-agent` after cleaning up finishes the job.
- On restart only agent records are restored; in-memory queued prompts are
  lost, as for project threads today. An agent whose thread or worktree folder
  has vanished is marked closed, mirroring the existing vanished-project rule.
- `preferred_model` is copied from the project at spawn, then independent.
  Cost is recorded in the agent's own state and rolled into the parent project
  and feature totals exactly as project runs are today; the footer shows the
  agent's own window usage.
- No cap on concurrent agents in the first cut; each is one Claude subprocess.

## Risks

- The state-key refactor touches many call sites; regressions in the
  single-thread path are the main risk. Mitigated by keeping `agent_id=None`
  identical to today and adding tests for both.
- Windows: worktree paths and long paths; `git worktree` must be run with the
  project directory as cwd.
- Two agents editing the same files in a shared (non-worktree) checkout can
  conflict. This is the user's call; the command help will say worktrees are
  the safe option.
- Bot restart: agent threads and queues must be restored from the agent files.

## Left to the builder

- Exact command names beyond `/spawn-agent` and `/close-agent`.
- Worktree location naming details and sanitising agent names.
- Test layout, and how the handful of `claude_prompt.py` touchpoints are staged.
- Whether `/list-agents` is worth adding.
