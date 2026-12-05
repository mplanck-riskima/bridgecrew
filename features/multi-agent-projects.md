# multi-agent-projects

Started: 2026-12-05
Completed: 2026-12-05
Cost: $0.0000

## Summary

A project can now run several Claude agents at once. `/spawn-agent` creates an agent: a Discord thread bound to one feature, with its own Claude session, queue, working directory, model, and cost counters. An agent can share the project checkout or get its own git worktree and branch. Single-thread projects behave exactly as before.

## Usage

- `/spawn-agent name [feature] [worktree] [base_branch]`: run in a project thread (or one of its agent threads, which counts as the parent).
  - `feature` defaults to a new feature named after the agent, and accepts an existing one (autocomplete).
  - `worktree` (default false) gives the agent its own checkout.
  - `base_branch` defaults to the branch checked out in the main project directory.
  - If a step fails, earlier steps (thread, worktree) are rolled back.
- `/close-agent`: run in the agent thread. It cancels the running process, clears the queue, stops the worker, removes the worktree if clean, marks the agent closed, then archives and locks the thread. Completing the agent's feature also closes it.

Discord cannot nest threads, so the agent thread is a sibling of the project thread in the same parent channel, named `agent: <project> / <name>`. Each thread links to the other.

## Worktrees

- Path: `<project_dir>/../.agent-worktrees/<project>-<name>`, branch `agent/<name>`.
- The bot never merges, rebases, or opens PRs. The branch is kept after close; merging is up to you.
- A worktree with uncommitted changes (`git status --porcelain` non-empty) is kept. The thread stays open with a note giving the path and branch. Re-run `/close-agent` after cleaning up.
- Exception: when the project is archived, a dirty worktree is still kept but the agent is closed and its thread archived. Use `git worktree repair` if the folder is moved or the link breaks later.

## Commands inside agent threads

`/status`, `/model`, `/cancel`, `/reset-context`, `/start-feature`, `/resume-feature`, `/complete-feature`, `/list-features`, `/clear-work`, and `/list-queue` act on the agent's scope. Feature files stay in the main project directory (the feature key for feature-mcp), so they are not part of an agent branch's commits.

## State scoping

Agent state lives in `.claude-bot/agents/<thread_id>.json`. Shared project state goes through `update_project_state(project_dir, fn)` in `core/state.py`, which holds a per-project lock with no `await` between load and save.

| Key | Scope |
|---|---|
| `active_feature_name`, `default_session_id`, `pending_feature_op` | agent (project keys stay for the parent thread) |
| `preferred_model` | agent, copied from the project at spawn |
| cost / usage counters, history | agent, rolled up into project and feature totals |
| `bridgecrew_project_id`, `persona_name`, `discord_channel_registered` | project only |

## One live session per feature

feature-mcp allows one live session per feature. `/spawn-agent` and `/start-feature` / `/resume-feature` in an agent thread refuse, naming the holder, if another live session (including the parent thread) holds the feature; they never force. The feature-mcp change: starting or resuming a feature no longer suspends features held by other live sessions. Restart the feature-mcp server to pick this up.

## Restart behavior

Agent records are restored from the agent files at startup. Queued prompts are lost, as for project threads. An agent whose thread or worktree folder has vanished is marked closed.

## Known limitations

- No cap on concurrent agents; each is one Claude subprocess.
- `/status` usage lines are global, not per agent.
- Agents sharing the main checkout can edit the same files; use `worktree` for safe parallel edits.
- The feature-mcp server must be restarted to pick up its change.
- Dashboard support is out of scope; agent runs report cost and activity against the parent project and feature.
