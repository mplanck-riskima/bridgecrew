# Multi-Agent Projects Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a project run any number of concurrent agents, each in its own Discord thread, feature, session, working directory (optionally a git worktree), and state file.

**Architecture:** Per-agent state files at `<project_dir>/.claude-bot/agents/<thread_id>.json` (approach B). `core/state.py` helpers gain an optional `agent_id`; all shared `state.json` read-modify-write goes through one locked `update_project_state` helper. Agents are registered in `ProjectManager`, resolved from the thread, and run Claude with `run_dir = agent.cwd` while feature-mcp keeps keying on the main project dir.

**Tech Stack:** Python 3, discord.py (`app_commands`), pytest + pytest-asyncio (`asyncio_mode = auto`), `git worktree` via subprocess.

**Spec:** `docs/superpowers/specs/2026-12-05-multi-agent-projects-design.md`

## Global Constraints

- The bot never merges, rebases, or opens PRs. Closing an agent removes the worktree folder but keeps the branch `agent/<name>`.
- Behavior with `agent_id=None` must be identical to today (existing tests in `tests/bot/` keep passing).
- Feature files are always written via feature-mcp against the **main project directory**; the agent's Claude process is told that directory as `project_dir` for every `feature_*` call.
- A worktree is "dirty" iff `git status --porcelain` is non-empty. Dirty worktrees are never removed and their thread is not archived/locked.
- "Sub-thread" = sibling thread in the project thread's **parent channel** (Discord cannot nest threads), named `agent: <project> / <name>`, linked both ways.
- Worktree path: `<project_dir>/../.agent-worktrees/<project>-<name>`, branch `agent/<name>`, default base = branch checked out in the main project dir.
- Every command is captains-only (`captains_only()` from `discord_cogs`).
- No cap on concurrent agents. Queued prompts are not persisted across restart.
- Windows: run git with `cwd=` the project dir; no shell quoting tricks.

## Review Focus

- Agent name with spaces, `/`, `..`, or non-ASCII → sanitized to `[a-z0-9-]`, empty result rejected; never escapes `.agent-worktrees`.
- `/spawn-agent` with a name that already has an active agent, or a branch `agent/<name>` that already exists → refused with a clear message, nothing created.
- Failure at any spawn step (git, thread creation, feature start) → earlier steps rolled back, no orphan thread/worktree/agent file.
- Restart with an agent file whose thread or worktree folder is gone → agent marked closed, bot still starts.
- A message in a closed agent's thread → ignored (no run).

---

### Task 1: Locked state helper and agent-scoped paths

**Files:**
- Modify: `core/state.py`
- Test: `tests/bot/test_state.py`

**Interfaces:**
- Produces: `state_path(project_dir: Path, agent_id: int | None = None) -> Path`; `load_project_state(project_dir, agent_id=None) -> dict`; `save_project_state(project_dir, state, agent_id=None) -> None`; `update_project_state(project_dir: Path, fn: Callable[[dict], None], agent_id: int | None = None) -> dict` (loads, calls `fn(state)` which mutates in place, saves, returns the new state; holds a per-`(resolved dir, agent_id)` `threading.RLock`). Missing agent file loads as `{"history": []}`.

- [ ] **Step 1: Write failing tests** in `tests/bot/test_state.py`: `test_agent_state_is_separate_file` (save with `agent_id=5`, assert `.claude-bot/agents/5.json` exists and project state untouched); `test_update_project_state_applies_fn_and_returns` ; `test_update_project_state_serializes_threads` (20 threads each increment `state["n"]`; final `n == 20`).
- [ ] **Step 2: Run** `pytest tests/bot/test_state.py -v` → new tests FAIL (names undefined).
- [ ] **Step 3: Implement** the four functions above in `core/state.py`, reusing `_atomic_write`; lock dict guarded by a module lock.
- [ ] **Step 4: Run** `pytest tests/bot/test_state.py -v` → PASS.
- [ ] **Step 5: Commit** `feat(state): agent-scoped state paths and locked update helper`.

### Task 2: Convert shared-state call sites to `update_project_state`

Behavior-neutral refactor; no agent code yet.

**Files:**
- Modify: `discord_cogs/claude_prompt.py`, `discord_cogs/features.py`, `discord_cogs/status.py`, `discord_cogs/personas.py`
- Test: `tests/bot/test_state_call_sites.py` (create)

**Interfaces:**
- Consumes: `update_project_state` (Task 1).
- Produces: no `load_project_state` → `await` → `save_project_state` sequence remains in these files.

- [ ] **Step 1: Write failing test** `test_no_load_await_save_pattern`: parse each listed file with `ast`; for every function, assert that between a `load_project_state`/alias call and a following `save_project_state`/alias call (same function) there is no `Await` node. (Aliases seen: `_lps*`, `_sps*`, `_save_ps*`, `_cost_state`, `_init_state`.)
- [ ] **Step 2: Run** it → FAIL, listing the offending functions (feature gate, `_feature_init_impl`, `_feature_complete_impl`, `_reset_context_impl`, cost update in `_run_stream`).
- [ ] **Step 3: Convert** each offender to a single `update_project_state(project_dir, lambda s: ...)` (or a named inner `def`), moving any `await` outside the mutation. Pure read-only `load_project_state` uses stay.
- [ ] **Step 4: Run** `pytest tests/bot -v` → PASS (including the new test and all existing tests).
- [ ] **Step 5: Commit** `refactor(state): route shared state writes through update_project_state`.

### Task 3: Agent model and store

**Files:**
- Create: `models/agent.py`, `core/agents.py`
- Test: `tests/bot/test_agents.py`

**Interfaces:**
- Produces: `@dataclass Agent(thread_id: int, project: str, name: str, feature_name: str, cwd: str, worktree: str | None = None, branch: str | None = None, base_branch: str | None = None, session_id: str = "", created_at: str, status: str = "active")` with `to_dict()`/`from_dict(data)`. `core/agents.py`: `sanitize_agent_name(raw: str) -> str` (raises `ValueError` if empty after sanitizing), `save_agent(project_dir: Path, agent: Agent) -> None`, `load_agents(project_dir: Path) -> list[Agent]` (skips corrupt files with a warning), `delete_agent_file(project_dir, thread_id) -> None`. Agent record is stored in the same file as the agent's state (keys `agent` plus the state keys), via Task 1 helpers.

- [ ] **Step 1: Write failing tests**: `test_sanitize_agent_name` (`"Fix Auth/UI!"`→`"fix-auth-ui"`, `"../x"`→`"x"`, `"!!!"` raises `ValueError`); `test_save_load_roundtrip`; `test_load_agents_skips_corrupt_file`; `test_agent_state_keys_preserved_on_save` (a `default_session_id` set via `update_project_state(..., agent_id=...)` survives `save_agent`).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** as specified; `save_agent` merges the `agent` key into the existing agent state file via `update_project_state`.
- [ ] **Step 4: Run** `pytest tests/bot/test_agents.py -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): agent model and per-agent state store`.

### Task 4: Git worktree helpers

**Files:**
- Create: `core/worktree.py`
- Test: `tests/bot/test_worktree.py`

**Interfaces:**
- Produces: `current_branch(project_dir: Path) -> str`; `branch_exists(project_dir: Path, branch: str) -> bool`; `create_worktree(project_dir: Path, project: str, name: str, base_branch: str) -> tuple[Path, str]` (returns `(worktree_path, branch)`; raises `WorktreeError` with git's stderr); `is_dirty(worktree: Path) -> bool`; `remove_worktree(project_dir: Path, worktree: Path) -> None` (raises `WorktreeError` if dirty; branch kept). All synchronous subprocess calls; callers use `asyncio.to_thread`.

- [ ] **Step 1: Write failing tests** against a real temp git repo fixture (`git init`, one commit): `test_create_worktree_makes_branch_and_dir`; `test_create_refuses_existing_branch`; `test_is_dirty_detects_untracked_and_modified`; `test_remove_keeps_branch`; `test_remove_refuses_dirty`; `test_path_stays_under_agent_worktrees`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** with `subprocess.run([...], cwd=project_dir, capture_output=True, text=True)`; `is_dirty` uses `git status --porcelain`.
- [ ] **Step 4: Run** `pytest tests/bot/test_worktree.py -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): git worktree helpers`.

### Task 5: ProjectManager agent registry

**Files:**
- Modify: `core/project_manager.py`
- Test: `tests/bot/test_agent_registry.py`

**Interfaces:**
- Consumes: `load_agents`, `save_agent` (Task 3).
- Produces on `ProjectManager`: `get_agent_by_thread(thread_id) -> Agent | None` (active only); `get_project_by_thread(thread_id)` now also resolves an agent thread to its parent project; `register_agent(agent: Agent) -> None`; `close_agent_record(thread_id) -> None` (status `closed`, saved, unmapped); `agents_for_project(name) -> list[Agent]`; `load_agents_from_disk() -> list[Agent]` called after projects load, marking agents closed when their `cwd` folder no longer exists.

- [ ] **Step 1: Write failing tests**: `test_agent_thread_resolves_to_parent_project`; `test_closed_agent_not_returned`; `test_load_marks_agent_closed_when_cwd_missing`; `test_project_thread_resolution_unchanged`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** with an in-memory `_thread_to_agent: dict[int, Agent]`; call `load_agents_from_disk()` from `sync_projects` after thread verification (and for thread-missing agents, mark closed — mirror the existing vanished-project rule).
- [ ] **Step 4: Run** `pytest tests/bot -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): resolve agent threads in ProjectManager`.

### Task 6: Run prompts in an agent's scope

**Files:**
- Modify: `discord_cogs/claude_prompt.py` (`QueuedPrompt`, `on_message`, `_process_prompt`, `_run_stream`)
- Test: `tests/bot/test_agent_prompt_scope.py`

**Interfaces:**
- Consumes: `get_agent_by_thread`, state helpers with `agent_id`.
- Produces: `QueuedPrompt.agent: Agent | None = None`; a helper `_scope_for(self, thread_id) -> tuple[Project | None, Path, Path, int | None]` returning `(project, project_dir, run_dir, agent_id)`; prompts from a closed or unknown agent thread are ignored.

- [ ] **Step 1: Write failing tests** (with `FakeClaudeRunner`): `test_agent_prompt_runs_in_agent_cwd` (runner receives `agent.cwd` as its working dir, feature lookup uses main `project_dir`); `test_agent_session_id_saved_to_agent_file_not_project_state`; `test_two_agent_threads_run_concurrently`; `test_closed_agent_thread_message_ignored`; `test_agent_cost_rolls_up_into_project_state` (project `state.json` totals increase via `update_project_state`).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**: `on_message` sets `queued.agent`; `_process_prompt` reads `default_session_id`, `active_feature_name`, `preferred_model`, `pending_feature_op` from the agent scope when `item.agent` is set (project scope otherwise), passes `run_dir=agent.cwd`, and writes session id/cost to agent scope then rolls cost into project scope. The system prompt for agent runs states the main `project_dir` to use for `feature_*` calls.
- [ ] **Step 4: Run** `pytest tests/bot -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): run prompts in agent scope`.

### Task 7: Feature operations in agent scope

**Files:**
- Modify: `discord_cogs/claude_prompt.py` (`_feature_init_impl`, `_feature_complete_impl`, `_reset_context_impl`, `QueuedFeatureOp`, `enqueue_*`), `discord_cogs/features.py` (`_resolve_project`, `/start-feature`, `/resume-feature`, `/complete-feature`, `/list-features`)
- Test: `tests/bot/test_agent_features.py`

**Interfaces:**
- Produces: `_resolve_project` returns an additional agent (`(project, project_dir, agent)`; update its callers); `QueuedFeatureOp.agent: Agent | None`; `holder_of_feature(project_dir: Path, feature_name: str) -> str | None` in `core/agents.py` returning a human label (`"agent <name>"`, `"the project thread"`) or `None` using `mcp_client.get_features`' live-session data.

- [ ] **Step 1: Write failing tests**: `test_start_feature_in_agent_thread_updates_agent_file_only`; `test_agent_feature_change_refused_when_held_by_other_session`; `test_complete_feature_in_agent_thread_triggers_close_agent` (calls `AgentCog.close_agent`, Task 9, via a seam `self.bot.cogs.get("AgentCog")`; stub in test); `test_list_features_shows_holder`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** so every `update_project_state`/`load_project_state` in these paths takes the agent id when present, and feature-mcp calls keep the main `project_dir`.
- [ ] **Step 4: Run** `pytest tests/bot -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): feature commands operate on agent scope`.

### Task 7b: feature-mcp must not suspend features held by other live sessions

Added during execution (plan defect found in Task 7): `feature-mcp/rest_api.py` (start ~L102-107, resume ~L159-160) and `feature-mcp/mcp_tools.py` (~L104-109, ~L166) suspend EVERY other active feature in the project on start/resume ("single-feature workflow"), so one agent starting a feature would suspend all other agents' features.

**Files:**
- Modify: `feature-mcp/rest_api.py`, `feature-mcp/mcp_tools.py`
- Test: `feature-mcp/tests/test_rest_api.py`, `feature-mcp/tests/test_tools.py`

**Interfaces:**
- Produces: in start and resume (both REST and MCP tool paths), an OTHER active feature is suspended only when `store.get_active_session_for_feature(pdir, other_name)` is `None` or equals the calling `session_id`. A different live session's feature stays active. The existing "suspend the feature already active for this session" step is unchanged. No data-model change.

- [ ] **Step 1: Write failing tests** (REST and tool paths): `test_start_does_not_suspend_feature_held_by_other_live_session` (session A on feat-a, session B starts feat-b; feat-a stays active and A's session stays registered); `test_start_still_suspends_orphaned_active_feature` (feat-a active with no live session is suspended as today); `test_resume_does_not_suspend_feature_held_by_other_live_session`; `test_same_session_switching_features_still_suspends_previous`.
- [ ] **Step 2: Run** `cd feature-mcp && ../venv/Scripts/python -m pytest -q` (venv of the main checkout, or whichever venv runs the existing feature-mcp tests) -> new tests FAIL.
- [ ] **Step 3: Implement** the condition in the four loops; share it via one helper if both modules can import it, otherwise a small local function per module.
- [ ] **Step 4: Run** the full feature-mcp test suite and `pytest tests/bot -q` from the repo root -> PASS.
- [ ] **Step 5: Commit** `fix(feature-mcp): keep features held by other live sessions active`.

### Task 8: `/spawn-agent`

**Files:**
- Create: `discord_cogs/agents.py` (`AgentCog`)
- Modify: `bot.py` (load the cog alongside the others)
- Test: `tests/bot/test_spawn_agent.py`

**Interfaces:**
- Consumes: Tasks 3–7 interfaces.
- Produces: `/spawn-agent name: str, feature: str | None, worktree: bool = False, base_branch: str | None` (`feature` has autocomplete reusing the `/resume-feature` fuzzy matcher); `AgentCog.spawn(interaction, name, feature, worktree, base_branch) -> Agent | None`.

- [ ] **Step 1: Write failing tests** with fake guild/thread objects: `test_spawn_creates_sibling_thread_and_links_both_ways`; `test_spawn_with_worktree_sets_cwd_and_branch`; `test_spawn_refused_when_feature_held`; `test_spawn_refused_for_duplicate_name_or_existing_branch`; `test_spawn_rolls_back_on_feature_start_failure` (thread deleted, worktree removed, agent file absent); `test_spawn_outside_project_thread_rejected`; `test_spawn_from_agent_thread_uses_project_base_branch`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** in the spec's order: validate → thread under `thread.parent` named `agent: <project> / <name>` → optional worktree via `asyncio.to_thread` → `save_agent` + `register_agent` → enqueue feature init (default feature name = sanitized agent name) → welcome message and cross-links; rollback in reverse order on any exception. Copy `preferred_model` from the project at spawn.
- [ ] **Step 4: Run** `pytest tests/bot -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): /spawn-agent`.

### Task 9: Closing agents

**Files:**
- Modify: `discord_cogs/agents.py`, `core/project_manager.py` (archive path)
- Test: `tests/bot/test_close_agent.py`

**Interfaces:**
- Produces: `/close-agent` (agent thread only); `AgentCog.close_agent(agent: Agent) -> str` returning `"closed"` or `"kept-dirty"`; `ProjectManager.archive_project_thread` closes the project's agents first.

- [ ] **Step 1: Write failing tests**: `test_close_cancels_run_clears_queue_and_archives`; `test_close_removes_clean_worktree_keeps_branch`; `test_close_dirty_worktree_keeps_thread_open_with_note` (note contains path and branch; agent stays `active`); `test_rerun_close_after_cleaning_finishes`; `test_archiving_project_closes_its_agents`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** in the spec's order (cancel process, clear queue/worker, dirty check, `remove_worktree`, `close_agent_record`, post closing note, archive+lock thread via the existing `archive_project_thread` pattern).
- [ ] **Step 4: Run** `pytest tests/bot -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): /close-agent and project-archive cascade`.

### Task 10: Remaining commands in agent threads

**Files:**
- Modify: `discord_cogs/status.py` (`/status`, `/cancel`, `/model`, `/reset-context`), `discord_cogs/claude_prompt.py` (`/clear-work`, `/list-queue` already thread-keyed; verify)
- Test: `tests/bot/test_agent_commands.py`

- [ ] **Step 1: Write failing tests**: `test_status_in_agent_thread_shows_agent_feature_branch_cwd`; `test_model_in_agent_thread_changes_agent_only`; `test_cancel_in_agent_thread_cancels_only_that_thread`; `test_reset_context_uses_agent_scope`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** by using the Task 7 `_resolve_project` agent return.
- [ ] **Step 4: Run** `pytest tests/bot -v` → PASS.
- [ ] **Step 5: Commit** `feat(agents): status, model, cancel, reset-context in agent threads`.

### Task 11: Documentation

**Files:**
- Create: `features/multi-agent-projects.md`
- Modify: `CLAUDE.md` (Features list entry, one line like the others)

- [ ] **Step 1: Write** the feature doc (usage of `/spawn-agent`, `/close-agent`, worktree behavior, shared-state rules) and the CLAUDE.md entry.
- [ ] **Step 2: Run** the full suite `./test-bot.sh` → PASS.
- [ ] **Step 3: Commit** `docs: multi-agent-projects feature doc`.

---

## Self-Review

- **Spec coverage:** data model → T3; state layer and shared-state safety → T1, T2; thread resolution → T5; `/spawn-agent` → T8; closing, dirty handling, project-archive cascade → T9; commands in agent threads → T7, T10; restart restore and vanished agents → T5; feature-held refusal → T7, T8; cost roll-up → T6; docs → T11. Dashboard is out of scope per spec.
- **Types:** `agent_id: int | None` (the thread id) everywhere; `Agent` fields match T3 in T5–T9; `_resolve_project` change in T7 is consumed by T10.
- **Risk call-out:** T2 and T6 touch many sites in the 2000-line `claude_prompt.py`; execute them in order and run the whole suite after each.
