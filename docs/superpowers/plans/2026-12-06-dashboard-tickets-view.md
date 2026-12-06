# Dashboard Tickets View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A dashboard view of tickets grouped by project, with status, note, work, schedule and create actions.

**Architecture:** The React app groups `GET /api/tickets` by project in the browser; no new endpoint. Small backend and bot changes keep each project's Discord thread current so work can always be dispatched.

**Tech Stack:** React 19, react-router 7, Tailwind (LCARS), vitest (new, dev only), FastAPI, PyMongo, pytest + mongomock, discord.py.

**Spec:** `docs/superpowers/specs/2026-12-06-dashboard-tickets-view-design.md`

## Global Constraints
- No reply, send, or draft approve/edit/reject control anywhere in the dashboard.
- All times entered and shown in Pacific (`America/Los_Angeles`), as the Orders page does.
- Client-supplied text renders as plain text: no HTML, no markdown.
- Title ≤120, description ≤4000; dashboard-filed tickets send `reporter_name: "dashboard"`.
- All ticket statuses: `backlog|new|triaged|in_progress|waiting_owner|resolved|closed`. "Open" = all but `resolved`, `closed`; it is the default filter.
- Never read `.env` files.

## Review Focus
- A ticket whose `project_id` is empty or matches no project is shown under "Unknown project", never dropped (Task 3).
- Dashboard unreachable during bot sync: sync completes for every project (Task 2).
- Open detail panel whose ticket leaves the filter after a status change: panel stays open with the new data (Task 4).
- Empty or past schedule time: submit is disabled (Task 4).
- `/projects/<name>` URL (not the id): the Tickets tab filters by the resolved `project_id` (Task 5).

---

### Task 1: Backend — channel fallback, park cancels work, UTC timestamps

**Files:**
- Modify: `dashboard/backend/app/tickets.py` (`resolve_work_channel`)
- Modify: `dashboard/backend/app/routers/tickets.py` (`patch_ticket`, `_serialize`)
- Test: `dashboard/backend/tests/test_ticket_work.py` (extend and update existing order tests), `dashboard/backend/tests/test_tickets_api.py`
- Modify if needed: `dashboard/backend/tests/conftest.py` (`mongo` fixture must also cover `projects_col`)

**Interfaces:**
- Produces: `resolve_work_channel(ticket, override="") -> str | None` with the new order; ticket API datetimes as `...Z` strings. `POST /api/tickets` is unchanged (empty channel stays empty).
- Order, `source_type == "discord"`: override → project's `discord_channel_id` → ticket's `discord_channel_id` → newest project mapping → newest project ticket channel.
- Order, WhatsApp: override → ticket channel → mapping for `source_id` → project's `discord_channel_id` → newest project mapping → newest ticket channel.

- [ ] **Step 1:** Write failing tests: `test_discord_ticket_prefers_project_channel_over_stored` (project `discord_channel_id="proj"`, ticket channel `"stale"` → `"proj"`); `test_discord_ticket_falls_back_to_stored_when_project_has_none`; `test_whatsapp_mapping_beats_project_channel`; `test_whatsapp_unmapped_uses_project_channel`; `test_patch_backlog_supersedes_pending_work_order` and the same for `waiting_owner` (order `enabled=True`, matching `ticket_id` → after PATCH `enabled is False`, `last_status == "superseded"`); `test_patch_triaged_keeps_work_order`; `test_ticket_response_datetimes_end_with_z` (`created_at`, `updated_at`, `history[0]["at"]`, `reply_drafts[0]["created_at"]`).
- [ ] **Step 2:** Run `pytest dashboard/backend/tests -q`; expect the new tests to FAIL.
- [ ] **Step 3:** Implement. Reuse `app.order_time.iso_z` for every datetime found recursively in `_serialize`. Add `backlog` and `waiting_owner` to the statuses that supersede (leave `_DONE_STATUSES`, used by `/work`, unchanged). Update existing tests that assert the old discord-ticket order.
- [ ] **Step 4:** Run `pytest dashboard/backend/tests -q`; expect all PASS.
- [ ] **Step 5:** Commit `feat(tickets): project-thread fallback, park cancels work, UTC timestamps`.

### Task 2: Bot — keep the project's thread id current

**Files:**
- Modify: `core/project_manager.py` (`sync_projects`, after the dashboard project link is applied)
- Modify: `discord_cogs/claude_prompt.py` (first-prompt registration, search `discord_channel_registered`)
- Test: `tests/bot/test_sync_thread_id.py` (follow the fixtures in `tests/bot/test_archive_threads.py`)

**Interfaces:**
- Consumes: `core.bridgecrew_client.update_project(project_id: str, updates: dict) -> bool`.
- Produces: after sync, dashboard project `discord_channel_id == str(<project thread id>)`.

- [ ] **Step 1:** Tests (patch `update_project`): `test_sync_writes_thread_id` (called with `(pid, {"discord_channel_id": "<thread id>"})`); `test_sync_writes_new_id_after_recreate`; `test_sync_survives_update_failure` (`update_project` raises → every project still has a result); `test_sync_skips_dashboard_archived_projects`; `test_sync_skips_when_no_thread`.
- [ ] **Step 2:** Run `pytest tests/bot/test_sync_thread_id.py -v`; expect FAIL.
- [ ] **Step 3:** Implement. `update_project` is blocking HTTP: call it through `asyncio.to_thread` inside try/except that logs a warning. The first-prompt write sends `str(project.thread_id)` instead of `str(message.channel.id)`.
- [ ] **Step 4:** Run `pytest tests/bot -q`; expect no new failures compared with before the change.
- [ ] **Step 5:** Commit `feat(bot): keep dashboard project thread id current on sync`.

### Task 3: Frontend data layer and vitest

**Files:**
- Modify: `dashboard/frontend/package.json` (+ lock): devDependency `vitest@^3`, script `"test": "vitest run"`
- Modify: `dashboard/frontend/src/lib/types.ts`, `dashboard/frontend/src/lib/api.ts`
- Create: `dashboard/frontend/src/lib/tickets.ts`, `dashboard/frontend/src/lib/pacific.ts` (move `toPacificLocal`, `minPacificLocal`, `formatPacific` out of `pages/Orders.tsx` and import them there)
- Test: `dashboard/frontend/src/lib/tickets.test.ts`

**Interfaces:**
- `types.ts`: `TicketStatus`, `Ticket` (`id, project_id, title, body, status, reporter{name,phone}, source_type: "group"|"dm"|"discord", created_by?, related_order_id?: string|null, history: {at,kind,text,status?}[], reply_drafts: {id,text,status,created_at}[], created_at, updated_at`). `Project` gains nothing it lacks; confirm `status` is present.
- `api.ts`: `getTickets(projectId?: string): Promise<Ticket[]>`; `updateTicket(id, {status?, note?}): Promise<Ticket>`; `workTicket(id, {run_at?, force?}): Promise<{order_id: string; scheduled_for: string|null; ticket: Ticket}>`; `createTicket({project_id,title,description,reporter_name}): Promise<Ticket>`; `getAllProjects(): Promise<Project[]>` (`/projects?include_archived=true`).
- `tickets.ts`:
  - `ALL_STATUSES: TicketStatus[]`; `type StatusFilter = "open" | TicketStatus`
  - `filterTickets(tickets: Ticket[], filter: StatusFilter): Ticket[]`
  - `groupByProject(tickets: Ticket[], projects: Project[]): TicketGroup[]` where `TicketGroup = {projectId: string; name: string; archived: boolean; tickets: Ticket[]; counts: Partial<Record<TicketStatus, number>>}`; groups and their tickets sorted by `updated_at` newest first; all unmatched ids merge into one group `{projectId: "", name: "Unknown project", archived: false}`
  - `sourceLabel(t: Ticket): "WhatsApp group"|"WhatsApp DM"|"Discord"|"Dashboard"` (`Dashboard` = discord with `created_by === "dashboard"`)
  - `workMode(t: Ticket, archived: boolean): "none"|"work"|"rerun"` (`none` if archived, resolved or closed; `rerun` if `in_progress` and `related_order_id`)
  - `errorDetail(e: unknown): string` — `api.ts` throws `Error("<status>: <body>")`; return the JSON `detail` string when present, else the message
  - `canSchedule(local: string): boolean` — non-empty and `>= minPacificLocal()`

- [ ] **Step 1:** Install vitest in `dashboard/frontend` (`npm install -D vitest@^3`) and write one test per function above, including: unknown and empty `project_id` land in "Unknown project"; "open" excludes resolved and closed; `workMode` for all branches; `errorDetail(new Error('409: {"detail":"busy"}')) === "busy"` and a non-JSON body falls through; `canSchedule("")` and a 2000 date are false.
- [ ] **Step 2:** `npm test`; expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `npm test` and `npm run build`; expect PASS.
- [ ] **Step 5:** Commit `feat(dashboard): ticket data layer and vitest`.

### Task 4: Tickets page, detail panel and actions

**Files:**
- Create: `dashboard/frontend/src/pages/Tickets.tsx`, `dashboard/frontend/src/components/tickets/TicketList.tsx`, `TicketPanel.tsx`, `NewTicketForm.tsx`
- Modify: `dashboard/frontend/src/App.tsx` (route `tickets`), `components/Layout.tsx` (`{ to: "/tickets", label: "TICKETS", sub: "Tickets" }` after Orders)

**Interfaces:**
- Consumes: everything from Task 3; `api.getOrders()` to show the linked order (name, `last_status`, `run_at` via `formatPacific`).
- Produces: `<TicketList projectId?: string />` — self-contained: fetches tickets, projects and orders, owns filter, panel, New ticket and 30 s refresh. With `projectId` it shows only that project, without group headers, and New ticket preselects it. Task 5 renders it.

Behaviour (from the spec):
- Collapsible section per project with per-status counts (counts cover all statuses, rows follow the filter).
- Rows: title, status, source, reporter, age, linked order.
- Panel: body, history oldest first, drafts read-only with status, linked order; looked up by id in the unfiltered data so it survives filter changes.
- Actions: status select + optional note; add note; by `workMode`: "Work now" + "Schedule work…" or "Force re-run" + "Reschedule" (both send `force: true` after `window.confirm`). `datetime-local` value is sent as `run_at` with no offset; submit disabled unless `canSchedule`.
- Buttons disabled while in flight. Errors show `errorDetail(e)` and refetch. A failed refresh keeps last data and shows a banner.
- New ticket: project select excludes archived; `maxLength` 120 / 4000.

- [ ] **Step 1:** Implement the components following the styling of `pages/Orders.tsx`.
- [ ] **Step 2:** `npm test` and `npm run build`; expect PASS.
- [ ] **Step 3:** Commit `feat(dashboard): tickets page with actions`.

### Task 5: Project Tickets tab and docs

**Files:**
- Modify: `dashboard/frontend/src/pages/ProjectDetail.tsx` (add `"tickets"` to `Tab`; render `<TicketList projectId={project.project_id} />`)
- Create: `features/dashboard-tickets.md`
- Modify: `CLAUDE.md` (Features list bullet), `features/discord-tickets.md` (new channel fallback order)

**Interfaces:** Consumes `<TicketList projectId />` from Task 4.

- [ ] **Step 1:** Add the tab; pass the resolved `project.project_id`, not the URL parameter.
- [ ] **Step 2:** Write the docs.
- [ ] **Step 3:** Run `npm test`, `npm run build`, `pytest dashboard/backend/tests -q`; expect PASS.
- [ ] **Step 4:** Commit `feat(dashboard): project tickets tab and docs`.
