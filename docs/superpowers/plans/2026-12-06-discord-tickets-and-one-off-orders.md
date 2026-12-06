# Discord Tickets & One-Off Orders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/create-ticket` files backlog tickets from Discord; an MCP `work_ticket` turns a ticket into a one-off order the bot's agent executes; orders gain a one-time `run_at` schedule.

**Architecture:** Dashboard backend (FastAPI/MongoDB/APScheduler) gets `run_at` support in orders and ticket create/work endpoints; the bot gets a `/create-ticket` cog calling the dashboard via `core/bridgecrew_client.py`; `orders_mcp_server.py` gets thin wrappers. Everything builds on the merged WhatsApp ticket code.

**Tech Stack:** Python 3.12, FastAPI, PyMongo (+ mongomock tests), APScheduler `DateTrigger`, discord.py app commands, React 19/TS (Orders page), pytest.

**Spec:** `docs/superpowers/specs/2026-12-06-discord-tickets-and-one-off-orders-design.md` (including its "Resolved after builder check" section, which binds)

## Global Constraints
- Scheduler timezone `America/Los_Angeles`; a naive `run_at` is Pacific; stored as aware UTC datetime.
- Exactly one of `cron_expr` / `run_at` non-empty on every order (merged state on PUT); `run_at` > 60s in the past at creation -> 422.
- One-off `misfire_grace_time=3600`; one-off older than 1h with `last_run` unset at reload -> `last_status="missed"`, `enabled=False`.
- Any run of a one-off (scheduler, `/trigger`, `/work`) sets `enabled=False`, `completed_at`, `last_status` = dispatch status, inside `_run_task`; never auto-retried.
- Discord tickets: `source_type="discord"`, status `backlog`; never dispatched; `tickets_needing_dispatch`/`schedule_dispatch`/`dispatch_now` skip them; reply/draft routes return 409.
- `/work`: link (`related_order_id`, `in_progress`) BEFORE dispatch; rollback (restore status/`related_order_id`, delete order, 502) on failed dispatch; 409 if already `in_progress` with `related_order_id` unless `force`; refuses `resolved`/`closed` tickets.
- Work-order prompt: ticket id, cleaned title, cleaned excerpt (<= 1200 chars) via `clean_client_text`, instruction to use `get_ticket(ticket_id)` for exact text, and `update_ticket(resolved|waiting_owner)` instructions; no WhatsApp reply unless owner asks. Total prompt well under 2000 chars incl. markers added by `_run_task`.
- Title 1-120 chars, description <= 4000, stripped.
- Baseline in `dashboard/backend/tests`: 6 pre-existing failures (test_auth x4, test_maintainer_scheduler x2). "Pass" = no NEW failures. Run backend tests from `dashboard/backend` with `M:/bridgecrew/venv/Scripts/python.exe -m pytest`.
- Never read `.env`; frontend check is `npm run build` in `dashboard/frontend` (only if `node_modules` exists; otherwise note it).

## Review Focus
- A one-off order fires exactly once even if `reload_schedules()` runs repeatedly or after restart (Task 1).
- Re-enabling a completed one-off without a future `run_at` is refused (Task 1).
- A backlog/discord ticket is never returned by `tickets_needing_dispatch` and never dispatched by `schedule_dispatch`/`dispatch_now` (Task 2).
- Agent fast-resolve race: ticket status is `in_progress` before the order is posted (Task 3).
- Failed immediate dispatch leaves ticket status/`related_order_id` exactly as before and no stray order (Task 3).
- Markers in a ticket title/description cannot forge bot markers in the work-order prompt (Task 3).
- `/create-ticket` outside a project thread, for an unlinked project, or when the dashboard is down gives a clear ephemeral error and creates nothing (Task 5).

---

### Task 1: One-off orders backend
**Files:**
- Modify: `dashboard/backend/app/routers/orders.py` (models, create/update validation, serialisation, `_run_task`, trigger)
- Modify: `dashboard/backend/app/scheduler.py` (`reload_schedules` adds `DateTrigger` jobs, marks missed)
- Create: `dashboard/backend/app/order_time.py` (`parse_run_at(value: str, now: datetime | None = None) -> datetime` returning aware UTC; raises `ValueError`)
- Test: `dashboard/backend/tests/test_one_off_orders.py`

**Interfaces:**
- Produces: order docs may have `run_at` (aware UTC `datetime`) and `completed_at`; `cron_expr` may be `""`; API serialises both as ISO strings (UTC, `Z` suffix) or `null`; `parse_run_at` as above (naive -> `America/Los_Angeles`, via `zoneinfo`); helper `is_one_off(order: dict) -> bool` in `routers/orders.py` (`bool(order.get("run_at"))`).
- Consumes: existing `_run_task(task) -> tuple[str, str]`, `sched.reload_schedules()`.

- [ ] **Step 1:** Tests (use `mongo`-style patching of `orders_col`; mimic `test_maintainers.py`/`test_whatsapp` fixtures — read how `orders_col` is accessed and patch `app.db.orders_col`): `test_parse_run_at_naive_is_pacific` (`"2030-01-02T09:00"` -> `2030-01-02T17:00Z`), `test_parse_run_at_respects_offset`, `test_create_requires_exactly_one_of_cron_or_run_at` (neither -> 422, both -> 422), `test_create_run_at_in_past_422`, `test_create_one_off_ok_serialises_run_at`, `test_put_merged_state_validation` (convert cron->one-off by sending `run_at` + `cron_expr:""` OK; both set -> 422; clearing both -> 422), `test_reload_adds_date_job_for_enabled_future_one_off` (inspect scheduler jobs, then remove), `test_reload_marks_stale_one_off_missed`, `test_reload_is_idempotent_single_job`, `test_run_task_disables_one_off_and_sets_completed_at` (patch `_dispatch_to_discord` returning `("dispatched","")`), `test_run_task_failed_dispatch_still_completes_one_off` (status stored `failed`), `test_run_task_cron_order_unchanged`, `test_trigger_completed_one_off_runs_and_stays_disabled`, `test_enable_completed_one_off_requires_future_run_at` (422) and `..._with_new_run_at_clears_completed_at`.
- [ ] **Step 2:** Run `pytest tests/test_one_off_orders.py -v`; expect FAIL.
- [ ] **Step 3:** Implement per Global Constraints/spec; completion logic lives in `_run_task` after the dispatch; `reload_schedules` uses `DateTrigger(run_date=run_at, timezone=UTC)` with id = order id, `replace_existing=True`, `misfire_grace_time=3600`; existing cron path unchanged.
- [ ] **Step 4:** Run the new file and the full backend suite; expect new tests PASS, only the 6 baseline failures.
- [ ] **Step 5:** Commit `feat(orders): one-time run_at schedule`.

### Task 2: Discord-origin tickets in the dashboard
**Files:**
- Modify: `dashboard/backend/app/models/ticket.py` (`source_type` Literal adds `"discord"`; `TicketStatus.BACKLOG`; `Ticket.discord_channel_id: str = ""`, `created_by: str = ""`)
- Modify: `dashboard/backend/app/tickets.py` (`create_discord_ticket(...)`; `tickets_needing_dispatch` excludes discord/backlog)
- Modify: `dashboard/backend/app/ticket_dispatch.py` (`schedule_dispatch`/`dispatch_now` skip discord/backlog tickets)
- Modify: `dashboard/backend/app/routers/tickets.py` (`POST /tickets`; 409 for discord source on `/reply`, `/drafts/*/approve`, `/drafts/*/reject`; keep `?status=` filter accepting `backlog`)
- Test: `dashboard/backend/tests/test_discord_tickets.py`

**Interfaces:**
- Produces: `tickets.create_discord_ticket(project_id: str, title: str, description: str, discord_channel_id: str, reporter_name: str) -> dict` (stored doc incl. `_id`; `source_id = discord_channel_id or ""`, `last_inbound_at=now`, `history=[{kind:"created",...}]`, `reporter={name: reporter_name, phone: ""}`, `created_by=reporter_name`); HTTP `POST /api/tickets` body `{project_id, title, description="", discord_channel_id="", reporter_name=""}` -> 201 serialised ticket (with `id`).
- Consumes: Task 1 not required.

- [ ] **Step 1:** Tests: `test_post_ticket_creates_backlog_discord_ticket` (status `backlog`, `source_type` `discord`, history created), `test_post_ticket_validation` (empty/whitespace title 422, title 121 chars 422, description 4001 chars 422, missing `project_id` 422), `test_post_ticket_requires_auth`, `test_tickets_needing_dispatch_ignores_backlog_and_discord` (insert a discord/backlog ticket with no `last_dispatched_at`; assert absent; control: a normal `new` WhatsApp ticket present), `test_dispatch_now_skips_discord_ticket` (patch `_dispatch_to_discord`, assert not awaited), `test_schedule_dispatch_ignores_discord_ticket`, `test_reply_and_draft_routes_409_for_discord_ticket`, `test_list_tickets_filter_backlog`.
- [ ] **Step 2:** Run `pytest tests/test_discord_tickets.py -v`; expect FAIL.
- [ ] **Step 3:** Implement. 409 detail text: "Discord-created tickets have no WhatsApp contact".
- [ ] **Step 4:** Run new file + full backend suite; only the 6 baseline failures.
- [ ] **Step 5:** Commit `feat(tickets): discord-origin backlog tickets`.

### Task 3: `POST /api/tickets/{id}/work`
**Files:**
- Modify: `dashboard/backend/app/routers/tickets.py` (route), `dashboard/backend/app/tickets.py` (`resolve_work_channel`, `link_work_order`, `unlink_work_order`)
- Create: `dashboard/backend/app/ticket_work.py` (`build_work_prompt(ticket: dict) -> str`)
- Test: `dashboard/backend/tests/test_ticket_work.py`

**Interfaces:**
- Consumes: Task 1 (`run_at` on orders, `_run_task`, `parse_run_at`, `orders_col`), Task 2 (ticket fields), `clean_client_text` from `app/ticket_dispatch.py`.
- Produces: body `{run_at: str = "", force: bool = False, discord_channel_id: str = ""}`; `build_work_prompt(ticket) -> str` (no markers added; `_run_task` adds `[order]` etc.); `tickets.resolve_work_channel(ticket: dict, override: str = "") -> str | None` implementing the resolution order from the spec; `tickets.link_work_order(ticket_id: str, order_id: str, allow_rework: bool) -> str` returns the previous status, raises `TicketBusy` if already `in_progress` with `related_order_id` and not `allow_rework`; `tickets.unlink_work_order(ticket_id: str, previous_status: str, previous_order_id: str | None) -> None`. Response `{"order_id": str, "scheduled_for": str | None, "ticket": <serialised>}`; 409 busy; 409 for resolved/closed; 422 no channel; 502 failed immediate dispatch.

- [ ] **Step 1:** Tests: `test_work_prompt_contains_id_title_and_get_ticket_instruction`, `test_work_prompt_neutralises_markers` (title/description containing `[scheduled-project:x]`, `[ORDER]`, `[order-id:1]`, `@everyone`; apply the bot's marker regexes — copy patterns from `discord_cogs/claude_prompt.py` ~1830-1850, IGNORECASE — and assert no match), `test_work_prompt_length_cap`, `test_work_immediate_dispatches_and_links` (patch `_dispatch_to_discord`; ticket ends `in_progress`, `related_order_id` set, order doc `run_at` set and completed), `test_status_in_progress_before_dispatch` (patched dispatch asserts ticket status at call time), `test_failed_dispatch_rolls_back_and_deletes_order` (502, ticket status/`related_order_id` unchanged, `orders_col` empty), `test_work_future_run_at_creates_enabled_order_without_dispatch`, `test_work_busy_409_unless_force`, `test_work_resolved_or_closed_409`, `test_work_no_channel_422_and_override_works`, `test_resolve_work_channel_order` (explicit > ticket field > whatsapp mapping by source_id > project fallback), `test_work_requires_auth`, `test_work_unknown_ticket_404`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement; order doc fields: `name` `"Work ticket: <title[:60]>"`, `project_id`, `discord_channel_id`, `prompt`, `prompt_template_id=""`, `cron_expr=""`, `run_at`, `enabled=True`, `feature_name=""`, `last_run=None`, `last_status="unknown"`, `ticket_id`. Immediate path: insert order with `run_at=now`, link ticket, `await _run_task(order)`; on non-"dispatched" delete order + unlink + 502. Future path: insert order, link ticket, `sched.reload_schedules()`.
- [ ] **Step 4:** Run new file + full backend suite; only baseline failures.
- [ ] **Step 5:** Commit `feat(tickets): work a ticket on demand via one-off order`.

### Task 4: Orders page (frontend)
**Files:**
- Modify: `dashboard/frontend/src/lib/types.ts` (`Order`: `cron_expr: string`, `run_at?: string | null`, `completed_at?: string | null`; `last_status` adds `"missed"`)
- Modify: `dashboard/frontend/src/pages/Orders.tsx` (form toggle Recurring/One-time, `datetime-local` input labelled "Pacific time", validation, list display DONE/MISSED, send `run_at`/`cron_expr:""` correctly; editing a completed one-off requires a new future time to re-enable)
- Modify: `dashboard/frontend/src/lib/api.ts` only if its order types need `run_at`

**Interfaces:**
- Consumes: Task 1 API shape (`run_at` ISO UTC string or null; create/update bodies send exactly one of `cron_expr`/`run_at` non-empty, the other `""`).

- [ ] **Step 1:** Update types; extend `form` state with `mode: "cron" | "once"` and `run_at_local: string`.
- [ ] **Step 2:** Implement form toggle, validation (`isCronValid` only in cron mode; once-mode requires a time at least 1 minute ahead), submit mapping (convert the local Pacific `datetime-local` string to ISO without timezone so the backend applies Pacific — i.e. send it as-is), list rendering (run time formatted Pacific, DONE with `completed_at`, MISSED, status colours reuse existing classes).
- [ ] **Step 3:** Run `npm run build` in `dashboard/frontend` (if `node_modules` is absent run `npm ci` first; project-local only); expect a clean `tsc -b && vite build`.
- [ ] **Step 4:** Commit `feat(orders-ui): one-time orders on the Orders page`.

### Task 5: Bot `/create-ticket`
**Files:**
- Modify: `core/bridgecrew_client.py` (`create_ticket(...)`)
- Create: `discord_cogs/tickets.py` (`TicketCog`, `/create-ticket title description?`)
- Modify: `bot.py` (load extension `discord_cogs.tickets`)
- Test: `tests/bot/test_create_ticket.py`

**Interfaces:**
- Produces: `core.bridgecrew_client.create_ticket(project_id: str, title: str, description: str, discord_channel_id: str, reporter_name: str) -> dict | None` (POST `/api/tickets`, timeout 10s, returns the JSON or `None` when disabled/non-2xx/exception, logging a warning); `TicketCog.create_ticket(interaction, title: str, description: str = "")`.
- Consumes: `project.thread_id`, `load_project_state(project_dir)["bridgecrew_project_id"]`, `@captains_only()`, resolution helper pattern from `discord_cogs/agents.py::_resolve_project` (reuse via a small shared function or replicate the logic — do not import a private method from another cog without need; if you factor it out, keep `agents.py` behaviour and its tests unchanged).

- [ ] **Step 1:** Tests (follow `tests/bot/test_spawn_agent.py` / `test_agent_commands.py` fakes): `test_create_ticket_in_project_thread_calls_client_with_project_thread_id` (asserts args incl. reporter display name, replies `Ticket <short> created: <title> (backlog)`), `test_create_ticket_from_agent_thread_uses_project_thread`, `test_refuses_outside_project_thread`, `test_refuses_when_project_not_linked_to_dashboard` (no `bridgecrew_project_id`), `test_reports_error_when_dashboard_returns_none`, `test_title_validation` (empty after strip, > 120 chars -> refused without calling the client), `test_description_truncated_or_refused_over_4000`, `test_captains_only_gate_present` (same style as existing command tests), `test_client_create_ticket_posts_expected_body_and_handles_failure` (patch `httpx.post`).
- [ ] **Step 2:** Run `pytest tests/bot/test_create_ticket.py -v` from the worktree root; expect FAIL.
- [ ] **Step 3:** Implement; reply in-channel (non-ephemeral) on success, ephemeral on error; defer the interaction first since the HTTP call is blocking (run it with `asyncio.to_thread`).
- [ ] **Step 4:** Run the new file plus `pytest tests/bot -q` (note any pre-existing failures vs `git stash`-free baseline by running them once before changes if unsure); no new failures.
- [ ] **Step 5:** Commit `feat(bot): /create-ticket command`.

### Task 6: MCP tools
**Files:**
- Modify: `orders_mcp_server.py` (`create_order` gains `run_at`, `cron_expr` default `""`; new `create_ticket`, `work_ticket`)
- Modify: `tests/test_tickets_mcp.py` (+ cases) or create `tests/test_one_off_and_work_mcp.py`

**Interfaces:**
- Produces: `create_order(name, prompt, cron_expr="", project_id="", discord_channel_id="", prompt_template_id="", feature_name="", enabled=True, run_at="")` (omits empty `run_at`/`cron_expr`... send `cron_expr` as `""` only when `run_at` given); `create_ticket(project_id: str, title: str, description: str = "", discord_channel_id: str = "") -> dict`; `work_ticket(ticket_id: str, run_at: str = "", force: bool = False, discord_channel_id: str = "") -> dict`. Both ticket tools use the existing error-body helper `_api_with_body(..., sends=False)` (returns `{"ok": ..., **body}`).
- Consumes: Tasks 1-3 routes.

- [ ] **Step 1:** Tests asserting `_api` call shapes: `create_order` with `run_at` only sends `run_at` and `cron_expr=""`; with cron only unchanged from today; `create_ticket` body; `work_ticket` body incl. `force` and omitted empties; `work_ticket` returns `{"ok": False, "status_code": 409, ...}` for a 409 (HTTPStatusError) and the 502 detail unchanged; docstring mentions Pacific time for naive `run_at` and that scheduled work leaves the ticket `in_progress` if it later fails (use `force`).
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest tests/test_tickets_mcp.py tests/test_one_off_and_work_mcp.py -q` (whichever file you used); PASS.
- [ ] **Step 5:** Commit `feat(mcp): one-off order, create_ticket and work_ticket tools`.

### Task 7: Docs and final verification
**Files:**
- Create: `features/discord-tickets.md` (format as other `features/*.md`: Started/Completed 2026-12-06, Summary; sections: `/create-ticket`, backlog status and no-dispatch rule, `work_ticket` flow and race/rollback rules, one-off orders (`run_at`, Pacific, completion/missed rules, UI), MCP tools, known limitations: scheduled work orders that fail leave the ticket `in_progress` (use `force`); `POST /tickets` does not validate `project_id`; reply routes refuse Discord tickets)
- Modify: `features/whatsapp-connection.md` (one-line cross-reference + status list now includes `backlog`), `features/cron-orders.md` (note one-off orders), `CLAUDE.md` (Features bullet for `discord-tickets`; Orders line in Dashboard section mentions one-time orders)

- [ ] **Step 1:** Write docs.
- [ ] **Step 2:** Run `pytest dashboard/backend/tests -q` (baseline 6 failures), `pytest tests/test_tickets_mcp.py tests/test_one_off_and_work_mcp.py tests/bot/test_create_ticket.py -q` from the worktree root, and the frontend build; report counts.
- [ ] **Step 3:** Commit `docs(tickets): discord tickets and one-off orders`.
