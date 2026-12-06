# Better Home Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the dashboard home with "Waiting on you", recent ticket activity by feature, and upcoming orders.

**Architecture:** Tickets gain an optional `feature_name`; `GET /orders` gains `next_run_at`. The home page is assembled in the browser from `/tickets`, `/orders` and all projects, with every inclusion and sorting rule in a pure module, `lib/home.ts`.

**Tech Stack:** FastAPI + PyMongo (mongomock in tests), discord.py, React 19 + Tailwind + TanStack Query, vitest.

**Spec:** `docs/superpowers/specs/2026-12-06-better-home-dashboard-design.md`

## Global Constraints

- No new dependencies. No migration: a missing `feature_name` means "no feature".
- No reply or draft-approval controls in the dashboard.
- Backlog tickets are never auto-dispatched.
- No cost panels or project roster on the home page.
- Times shown for orders are Pacific. Data refreshes every 30s.
- Six backend tests in `test_auth.py` and `test_maintainer_scheduler.py` already fail; no others may.
- Work on branch `better-home-dashboard`. Commit after each task, ending messages with the session's attribution line.
- Python: run tests with `venv/Scripts/python -m pytest` from the repo root (backend: from `dashboard/backend`, with `../../venv/Scripts/python`).

## Review Focus

- A feature name containing `[`, `]` or a newline would corrupt the order markers: rejected with 422 (Task 1).
- An enabled order with no scheduler job (bad cron, scheduler not started): `next_run_at` is null, not a 500 (Task 2).
- Old tickets lacking `feature_name`, `reply_drafts` or `last_dispatched_at`: read as "no feature", no crash (Task 6).
- A ticket whose project record is gone: shown as "Unknown project", never dropped (Task 6).
- One feed fails to load: the page says so and never claims "nothing waiting" (Task 7).

---

### Task 1: Ticket `feature_name` in the backend

**Files:**
- Modify: `dashboard/backend/app/models/ticket.py`, `app/tickets.py`, `app/routers/tickets.py`
- Test: `dashboard/backend/tests/test_ticket_feature.py` (new; copy the `client`, `KEY`, `H` setup from `test_ticket_work.py`)

**Interfaces:**
- Produces: `Ticket.feature_name: str = ""`; `create_discord_ticket(..., feature_name: str = "")`; `tickets.set_feature(ticket_id: str, feature_name: str) -> dict`; `POST /api/tickets` and `PATCH /api/tickets/{id}` accept `feature_name`.

- [ ] **Step 1: Write failing tests**

```python
def _make(client, **extra):
    return client.post("/api/tickets", headers=H, json={"project_id": "p1", "title": "T", **extra}).json()

def test_create_stores_feature(client):
    assert _make(client, feature_name="  billing ")["feature_name"] == "billing"

def test_patch_feature_only_keeps_status_and_empty_clears(client):
    tid = _make(client)["id"]
    r = client.patch(f"/api/tickets/{tid}", headers=H, json={"feature_name": "billing"}).json()
    assert (r["feature_name"], r["status"]) == ("billing", "backlog")
    r = client.patch(f"/api/tickets/{tid}", headers=H, json={"note": "x"}).json()
    assert r["feature_name"] == "billing"
    r = client.patch(f"/api/tickets/{tid}", headers=H, json={"feature_name": ""}).json()
    assert r["feature_name"] == ""

@pytest.mark.parametrize("bad", ["a]b", "[order]", "a\nb", "x" * 101])
def test_unsafe_feature_names_rejected(client, bad):
    tid = _make(client)["id"]
    assert client.patch(f"/api/tickets/{tid}", headers=H, json={"feature_name": bad}).status_code == 422

def test_work_order_carries_feature(client, mongo, monkeypatch):
    from app import db, scheduler as sched
    monkeypatch.setattr(db, "orders_col", lambda: mongo["orders"])
    monkeypatch.setattr(sched, "reload_schedules", lambda: None)
    tid = _make(client, feature_name="billing", discord_channel_id="123")["id"]
    r = client.post(f"/api/tickets/{tid}/work", headers=H, json={"run_at": "2099-01-01T09:00"})
    assert r.status_code == 200
    assert mongo["orders"].find_one()["feature_name"] == "billing"
```

- [ ] **Step 2:** Run `pytest tests/test_ticket_feature.py -q`. Expected: failures on missing `feature_name`.
- [ ] **Step 3: Implement.** In the router add `FeatureName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100, pattern=r"^[^\[\]\r\n]*$")]`; `TicketCreate.feature_name: FeatureName = ""`; `TicketPatch.feature_name: FeatureName | None = None`. In `patch_ticket`, when it is not None call `store.set_feature` (sets the field and `updated_at`, no history entry, raises `TicketNotFound`) before the status/note branches. In `work_ticket`, set the order's `"feature_name": ticket.get("feature_name", "")`.
- [ ] **Step 4:** Run `pytest tests -q`. Expected: only the six known failures.
- [ ] **Step 5:** Commit `feat(tickets): optional feature on tickets, carried to work orders`.

### Task 2: `next_run_at` on `GET /orders`

**Files:**
- Modify: `dashboard/backend/app/scheduler.py`, `app/routers/orders.py`
- Test: `dashboard/backend/tests/test_order_next_run.py`

**Interfaces:**
- Produces: `scheduler.next_run_at(order_id: str) -> datetime | None`; each `GET /orders` item has `next_run_at: str | null` (`...Z`).

- [ ] **Step 1: Write failing tests** (same `client` setup, plus `monkeypatch.setattr(orders_router, "orders_col", lambda: mongo["orders"])`)

```python
class _Job:
    next_run_time = datetime(2099, 1, 1, 17, 0, tzinfo=UTC)

def test_next_run_comes_from_scheduler_job(client, mongo, monkeypatch):
    a = str(mongo["orders"].insert_one({"name": "a", "enabled": True}).inserted_id)
    mongo["orders"].insert_one({"name": "b", "enabled": True})   # no job
    monkeypatch.setattr(sched, "get_scheduler",
                        lambda: SimpleNamespace(get_job=lambda i: _Job() if i == a else None))
    out = {o["name"]: o["next_run_at"] for o in client.get("/api/orders", headers=H).json()}
    assert out["a"].startswith("2099-01-01T17:00") and out["a"].endswith("Z")
    assert out["b"] is None

def test_pending_job_without_next_run_time_is_null(client, mongo, monkeypatch):
    mongo["orders"].insert_one({"name": "a", "enabled": True})
    monkeypatch.setattr(sched, "get_scheduler", lambda: SimpleNamespace(get_job=lambda i: object()))
    assert client.get("/api/orders", headers=H).json()[0]["next_run_at"] is None
```

- [ ] **Step 2:** Run the file. Expected: `KeyError: 'next_run_at'`.
- [ ] **Step 3:** Implement `next_run_at` with `get_scheduler().get_job(order_id)` and `getattr(job, "next_run_time", None)`; add it in `_serialize` via `iso_z`, null when the order is not enabled.
- [ ] **Step 4:** Run `pytest tests -q`. Expected: only the six known failures.
- [ ] **Step 5:** Commit `feat(orders): report next run time`.

### Task 3: Agent tools and prompts

**Files:**
- Modify: `orders_mcp_server.py` (`create_ticket`, `update_ticket`), `dashboard/backend/app/ticket_dispatch.py`, `app/ticket_work.py`
- Test: `tests/test_tickets_mcp.py`, `dashboard/backend/tests/test_ticket_work.py`, `test_ticket_dispatch.py`

**Interfaces:**
- Consumes: Task 1 API.
- Produces: `create_ticket(..., feature_name: str = "")`, `update_ticket(..., feature_name: str = "")` (empty = unchanged).

- [ ] **Step 1: Write failing tests**, following each file's existing style: both MCP tools send `feature_name` in the JSON body when given, and `update_ticket` omits it when empty; `build_work_prompt(ticket)` and the triage prompt contain `feature_name` for a ticket with none, and do not when it already has one; both stay within their existing length limits.
- [ ] **Step 2:** Run those three files. Expected: new tests fail.
- [ ] **Step 3:** Implement. Prompt line, exact: `- This ticket has no feature. If one clearly applies, set it with update_ticket(feature_name=...).`
- [ ] **Step 4:** Run bot and backend suites. Expected: only the six known failures.
- [ ] **Step 5:** Commit `feat(tickets): agents can set a ticket's feature`.

### Task 4: `/create-ticket` fills the feature

**Files:**
- Modify: `discord_cogs/tickets.py`, `core/bridgecrew_client.py:360`
- Test: `tests/bot/test_create_ticket.py`

**Interfaces:**
- Consumes: Task 1 API.
- Produces: `bridgecrew_client.create_ticket(project_id, title, description, discord_channel_id, reporter_name, feature_name: str = "")`.

- [ ] **Step 1: Write failing tests** (existing style): project thread with `active_feature_name="billing"` in state and `billing` active in `mcp_client.get_features` passes `feature_name="billing"`; the same feature `completed` passes `""`; no active feature passes `""`; an agent thread passes the agent's feature; `get_features` raising passes `""` and still creates the ticket.
- [ ] **Step 2:** Run the file. Expected: new tests fail.
- [ ] **Step 3:** Implement `TicketCog._thread_feature(project_dir, channel_id) -> str`. Agent threads read the agent's state/`feature_name`; others read project state. A name containing `[`, `]`, a newline or over 100 characters becomes `""`.
- [ ] **Step 4:** Run `pytest tests -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(bot): /create-ticket records the thread's feature`.

### Task 5: Orders skip completed or agent-held features

**Files:**
- Modify: `discord_cogs/claude_prompt.py` (block "Override feature/session when a scheduled order specifies a feature by name")
- Test: `tests/bot/test_order_feature.py`

**Interfaces:**
- Consumes: `core.agents.agent_held_features(project_dir) -> set[str]`.

- [ ] **Step 1: Write failing tests** driving `_process_prompt` with a `[order] [order-feature:billing]` prompt in the project thread and capturing `_run_stream` kwargs (pattern in `tests/bot/test_main_channel_model.py`). Assert: active feature gives its `session_id`; `completed` feature gives the thread's `default_session_id`; a feature in `agent_held_features` gives the thread's `default_session_id`.
- [ ] **Step 2:** Run. Expected: the completed and held cases fail.
- [ ] **Step 3:** Skip the override when the feature's `status == "completed"`, or when `agent_id is None` and the name is in `agent_held_features`. Log which and why.
- [ ] **Step 4:** Run `pytest tests -q`. Expected: all pass.
- [ ] **Step 5:** Commit `fix(bot): orders don't reopen finished or agent-held features`.

### Task 6: Home page rules (`lib/home.ts`)

**Files:**
- Create: `dashboard/frontend/src/lib/home.ts`, `home.test.ts`
- Modify: `src/lib/types.ts` (`Ticket.feature_name?: string`, `Ticket.last_dispatched_at?: string | null`, `Order.next_run_at?: string | null`)

**Interfaces (Produces):**

```ts
export type Reason = "needs your call" | "approve in Discord" | "draft expired"
  | "check WhatsApp" | "not sent to an agent" | "backlog";
export interface TicketRow { ticket: Ticket; reason: Reason; since: string }
export interface FeatureGroup<T> { key: string; project: string; feature: string; rows: T[] }  // feature "" => "no feature"
export function needsAction(tickets: Ticket[], projects: Project[], now: Date): FeatureGroup<TicketRow>[];
export function backlog(tickets: Ticket[], projects: Project[]): FeatureGroup<TicketRow>[];
export function recentActivity(tickets: Ticket[], projects: Project[], now: Date):
  FeatureGroup<{ ticket: Ticket; event: string; at: string }>[];
export function troubledOrders(orders: Order[]): Order[];
export function upcomingOrders(orders: Order[]): Order[];
```

Rules are the spec's "The page" section. Precedence for a ticket matching several: needs your call, draft, check WhatsApp, not sent. `since`: the status-change entry, draft `created_at`, `reply_unknown` entry, or `created_at` respectively; for backlog, `created_at`. All functions drop archived projects' tickets.

- [ ] **Step 1: Write failing tests**, one per line, with a `ticket(overrides)` factory and fixed `now`:
  - `waiting_owner` ticket is in `needsAction`, reason "needs your call"
  - pending draft: "approve in Discord"; created 49h ago: "draft expired"
  - draft on `resolved` ticket still listed; on `closed` not
  - draft followed by a later `reply` history entry not listed
  - `sending` draft 9 min old not listed, 11 min old "check WhatsApp"; `send_unknown` "check WhatsApp"
  - `reply_unknown` with no later `reply`: "check WhatsApp"
  - WhatsApp `new`, no `last_dispatched_at`: listed after 61 min, not after 59; discord source never
  - ticket matching two rules appears once
  - `backlog` returns all of 60 backlog tickets, newest first
  - `needsAction` groups and rows are longest-waiting first
  - `recentActivity`: 6-day-old entry in, 8-day-old out; one row per ticket with its latest entry
  - missing `feature_name` / `reply_drafts` / `last_dispatched_at` does not throw; `feature === ""`
  - unknown `project_id` grouped as "Unknown project"; archived project dropped
  - `troubledOrders`: recurring enabled `failed` in, recurring disabled out, one-off `missed` and `skipped` in, recurring `skipped` out
  - `upcomingOrders`: only enabled with `next_run_at`, soonest first
- [ ] **Step 2:** `npm test` in `dashboard/frontend`. Expected: FAIL, module not found.
- [ ] **Step 3:** Implement the module.
- [ ] **Step 4:** `npm test`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(dashboard): home page rules`.

### Task 7: Home page and feature picker

**Files:**
- Rewrite: `src/pages/Dashboard.tsx`
- Create: `src/components/home/{WaitingSection,ActivitySection,UpcomingSection}.tsx`
- Modify: `src/components/tickets/TicketPanel.tsx`, `NewTicketForm.tsx`, `src/lib/api.ts`

**Interfaces:**
- Consumes: Task 6 functions; `api.getTickets()`, `api.getOrders()`, `api.getAllProjects()` with the query keys and 30s interval used in `TicketList.tsx`.
- Produces: `api.createTicket` and `api.updateTicket` accept `feature_name?: string`.

- [ ] **Step 1:** Build the page in spec order: Waiting on you (Needs action, including `troubledOrders`; then Backlog), Recent ticket activity, Upcoming orders (`formatPacific(next_run_at)`). Ticket rows open `TicketPanel` as `TicketList` does; order rows link to `/orders`. Empty copy: "Nothing waiting on you", "No ticket activity this week", "No upcoming orders". Show an empty message only when its feeds loaded; on error show `errorDetail(error)` in that section.
- [ ] **Step 2:** Add an optional "Feature" select to `NewTicketForm` (from `api.getFeatures({ project_id })`, non-completed, reset on project change) and a Feature select to `TicketPanel` that PATCHes `feature_name` on change, keeping the current value listed even if completed or unknown.
- [ ] **Step 3:** `npm test && npm run build`. Expected: pass, no type errors.
- [ ] **Step 4:** Run the app and check at desktop and 390px widths: sections render, a ticket opens, no cost or roster panels; with `/api/orders` blocked, Waiting on you shows an error and not "Nothing waiting on you". If sign-in or data prevents this, say so in the report.
- [ ] **Step 5:** Commit `feat(dashboard): new home page`.

### Task 8: Ticket intake endpoint

**Files:**
- Create: `dashboard/backend/app/routers/ticket_intake.py`, `dashboard/backend/tests/test_ticket_intake.py`
- Modify: `app/config.py` (`TICKET_API_KEY: str = ""`), `app/main.py` (mount without `require_auth`, as `notice`), `app/models/ticket.py` (`"external"`, `external_ref: str = ""`), `app/tickets.py`, `app/routers/tickets.py`, `app/ticket_dispatch.py`, `app/ticket_work.py`, `frontend/src/lib/tickets.ts`, `types.ts`

**Interfaces:**
- Produces: `tickets.create_external_ticket(project_id, title, description, source, external_ref, feature_name) -> tuple[dict, bool]` (bool: created); `POST /api/ticket-intake` as the spec's "Ticket intake" section.

- [ ] **Step 1: Write failing tests** for: 503 unset key; 401 wrong key and for `BRIDGECREW_API_KEY`; the ticket key rejected by `GET /api/tickets`; 201 by project name and by id, stored `backlog`/`external`; 404 unknown and archived; repeat `external_ref` gives 200, same id, `created: false`, one more history entry; different source or a resolved ticket gives a new one; response keys exactly `{id, created}`; 429 on the 31st call; 422 for unsafe `feature_name`; an external ticket moved to `new` is absent from `tickets_needing_dispatch()`; `/reply` gives 409; `resolve_work_channel` returns the project's channel; the work prompt contains `outside system` and no raw `[`. In `tickets.test.ts`: `sourceLabel` of external is `External: <source_id>`.
- [ ] **Step 2:** Run. Expected: fail (no route).
- [ ] **Step 3:** Implement. Treat `external` like `discord` everywhere a Discord ticket is excluded from dispatch, replies and WhatsApp routing.
- [ ] **Step 4:** Run backend and frontend suites. Expected: only the six known failures.
- [ ] **Step 5:** Commit `feat(tickets): intake endpoint for outside systems`.

### Task 9: Docs

**Files:**
- Create: `features/better-home-dashboard.md`, `features/ticket-intake.md` (endpoint, `TICKET_API_KEY`, curl example)
- Modify: `CLAUDE.md` (Features list)

- [ ] **Step 1:** Describe the page, the `feature_name` field, the order-feature rule, and that the bot needs a restart after deploy.
- [ ] **Step 2:** Run all three suites once more and record the counts.
- [ ] **Step 3:** Commit `docs: better-home-dashboard`.
