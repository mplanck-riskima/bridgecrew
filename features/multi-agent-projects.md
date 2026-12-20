# multi-agent-projects

## Summary

A project can now run several Claude agents at once. `/spawn-agent` creates an agent: a Discord thread bound to one feature, with its own Claude session, queue, working directory, model, and cost counters. An agent can share the project checkout or get its own git worktree and branch. Single-thread projects behave exactly as before.

## Usage

- `/spawn-agent name [feature] [worktree] [base_branch]`: run in a project thread (or one of its agent threads, which counts as the parent).
  - `feature` defaults to a new feature named after the agent, and accepts an existing one (autocomplete).
  - `worktree` (default false) gives the agent its own checkout.
  - `base_branch` defaults to the branch checked out in the main project directory.
  - If a step fails, earlier steps (thread, worktree) are rolled back. The feature start itself runs later in the agent's queue; if it fails (feature held elsewhere, feature-mcp conflict or error), the new agent is closed again: thread archived, clean worktree removed, the new `agent/<name>` branch deleted if it has no commits, and the reason posted in the project thread.
- `/close-agent`: run in the agent thread. It cancels the running process, clears the queue, stops the worker, removes the worktree if clean, marks the agent closed, then archives and locks the thread. If the agent's feature is not completed, the feature is left as is but the agent's feature-mcp session lock on it is released (abandoned), so it can be resumed elsewhere. Completing the agent's feature also closes it; for worktree agents the completion run commits its `CLAUDE.md` edit on the agent branch so the worktree is clean.
- `/list-agents`: run in a project thread or one of its agent threads. Privately lists the project's active agents, oldest first: thread link, feature, branch or shared checkout, busy/idle, and the number of queued prompts. Closed agents are not listed.
- `/kill-agents`: run in a project thread or one of its agent threads. Closes and archives every active agent of the project (same cleanup as `/close-agent`). Agents whose worktree has uncommitted changes stay open and are listed in the reply; failures are reported per agent.

Discord cannot nest threads, so the agent thread is a sibling of the project thread in the same parent channel, named `agent: <project> / <name>`. Each thread links to the other.

## Worktrees

- Path: `<project_dir>/../.agent-worktrees/<project>-<name>`, branch `agent/<name>`.
- The bot never merges, rebases, or opens PRs. The branch is kept after close; merging is up to you.
- A worktree with uncommitted changes (`git status --porcelain` non-empty) is kept. The thread stays open with a note giving the path and branch. Re-run `/close-agent` after cleaning up.
- Exception: when the project is archived, a dirty worktree is still kept but the agent is closed and its thread archived. `/archive-project` moves the repository to `.archived/<name>`, which detaches the kept worktree; the close note tells you to run `git worktree repair <worktree>` from `.archived/<name>`. This is advice for you; the bot never runs it.

## Commands inside agent threads

Commands that act on the agent's scope include `/status`, `/model`, `/cancel`, `/reset-context`, `/start-feature`, `/resume-feature`, `/complete-feature`, `/list-features`, `/clear-work`, and `/list-queue` (others, such as `/discard-feature` and `/resume-session`, also resolve the agent). `/status` in an agent thread shows the agent's feature, session, branch and working directory, but no persona line (personas are project-only). Feature files stay in the main project directory (the feature key for feature-mcp), so they are not part of an agent branch's commits.

## State scoping

Agent state lives in `.claude-bot/agents/<thread_id>.json`. State writes go through `update_project_state(project_dir, fn, agent_id=None)` in `core/state.py`, which holds a lock per state file (one for the project, one per agent) with no `await` between load and save.

| Key | Scope |
|---|---|
| `active_feature_name`, `default_session_id`, `pending_feature_op` | agent (project keys stay for the parent thread) |
| `preferred_model` | agent, copied from the project at spawn |
| `history` | agent only (not rolled up into the project) |
| `_session_cost_<session>` accumulator | agent, also rolled up into the project state |
| feature cost / tokens | feature-mcp totals, via `post_cost` with the agent's session |
| `/status` usage lines | global (not per agent or project) |
| `bridgecrew_project_id`, `persona_name`, `discord_channel_registered` | project only |

## One live session per feature

feature-mcp allows one live session per feature. `/spawn-agent` and `/start-feature` / `/resume-feature` in an agent thread refuse, naming the holder, if another live session (including the parent thread) holds the feature; they never force.

feature-mcp still suspends every other active feature of the project when a feature is started or resumed (the single-feature rule, unchanged for CLI use and plain projects). The change is an opt-in: the start/resume REST payloads (and the `feature_start` / `feature_resume` tools) accept `keep_active_sessions`, a list of session ids; an other active feature is kept active only if its live session is in that list. The bot fills it with the live sessions of the other bot scopes (other active agents, plus the project thread when an agent is the caller), never the caller's own, so a scope switching features still suspends its previous one. Restart the feature-mcp server to pick this up.

Project-thread fallbacks that pick "any active feature" (when the thread's session is unknown to feature-mcp, `/status`, `/reset-context`) skip features held by active agents; agent threads never use that fallback. `/repair-project` does not count agents' concurrent active features as corruption and never offers to suspend them.

## Restart behavior

Agent records are restored from the agent files at startup. Queued prompts are lost, as for project threads. An agent whose thread or worktree folder has vanished is marked closed.

## Known limitations

- No cap on concurrent agents; each is one Claude subprocess.
- `/status` usage lines are global, not per agent.
- `/close-agent` releases the agent's feature-mcp locks only for its own (uncompleted) feature.
- Agents sharing the main checkout can edit the same files; use `worktree` for safe parallel edits.
- The feature-mcp server must be restarted to pick up its change.
- Dashboard support is out of scope; agent runs report cost and activity against the parent project and feature.
