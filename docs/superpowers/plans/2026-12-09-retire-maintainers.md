# Retire Maintainers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn every project maintainer into a recurring order, then remove all maintainer code.

**Architecture:** Two stages with a hard gate between them. Stage 1 adds a one-off migration script and an ORDERS tab on the project page, leaving the maintainer code in place. Stage 2 (a separate run, started only after the owner runs the script) deletes the maintainer code.

**Tech Stack:** Python 3.14, FastAPI, pymongo (mongomock in tests), APScheduler; React 19, react-router 7, @tanstack/react-query, vitest.

**Spec:** `docs/superpowers/specs/2026-12-09-retire-maintainers-design.md`

## Global Constraints

- Never run the migration script, start the backend, or touch any real database or Discord. Tests use mongomock only; UI checks use stubbed `/api/` responses and `vite preview` (the dev server cannot resolve the `M:` drive alias).
- The `project_maintainers` collection is never dropped.
- Other sessions edit `main` (including `dashboard/backend/app/routers/orders.py`): work in a worktree (`.worktrees/<branch>`), never switch branches or `git add -A` in the main folder.
- No merge or push unless the owner asks. Commit messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- Backend commands run from `dashboard/backend` (`python -m pytest -q -p no:cacheprovider`); frontend from `dashboard/frontend` (`npm test`, `npm run build`; restore `tsconfig.tsbuildinfo` with `git checkout` afterwards).
- Baseline before Stage 1: backend has 6 failing tests (4 in `test_auth.py`, 2 in `test_maintainer_scheduler.py`); frontend 52 passing.

## Review Focus

1. A maintainer whose project is missing or has no `discord_channel_id`: reported and skipped, no order created, maintainer left enabled (Task 1 test).
2. Re-running after a crash between "order inserted" and "maintainer disabled": no second order, maintainer gets disabled (Task 1 test).
3. Old maintainer documents missing optional fields (`log_sources`, `last_run`, ...): no KeyError (Task 1 test).
4. `--dry-run` writes nothing (Task 1 test).
5. Opening "+ New Order" from a project tab must not look "unsaved" and must return to the project page (Task 2 test, Task 3 browser check).

---

## STAGE 1: migrate (worktree `.worktrees/retire-maintainers-migrate`, branch `retire-maintainers-migrate`)

### Task 1: Migration script

**Files:**
- Create: `dashboard/backend/migrate_maintainers_to_orders.py`, `dashboard/backend/tests/test_migrate_maintainers.py`

**Interfaces:**
- Produces:
```python
@dataclass
class Result:
    maintainer_id: str
    name: str
    action: str   # "created" | "already-migrated" | "skipped"
    detail: str = ""

def build_prompt(project_name: str, maintainer: dict) -> str   # same text as app.routers.maintainers._build_prompt, minus the trailing "\n\n[scheduled-order][maintainer-run:N]"; uses .get(..., "") for the three text fields
def migrate(db, dry_run: bool = False) -> list[Result]          # db is a pymongo Database
def main(argv: list[str] | None = None) -> int                  # --dry-run flag; reads MONGODB_URI (required) and MONGODB_DATABASE (default as in app/config.py)
```

Behaviour of `migrate` (collections `project_maintainers`, `scheduled_tasks`, `projects`):
- Project = `projects.find_one({"project_id": m["project_id"]})`. Missing project, or empty `discord_channel_id` → `skipped` with the reason; change nothing.
- If an order with `migrated_from_maintainer == str(m["_id"])` exists → `already-migrated`; make sure the maintainer is `enabled: False` (write only when not dry-run).
- Otherwise insert an order with exactly the fields `create_order` in `app/routers/orders.py` writes: `name`, `project_id`, `prompt` (=`build_prompt`), `prompt_template_id: ""`, `discord_channel_id` (the project's), `cron_expr`, `run_at: None`, `completed_at: None`, `enabled` (copied), `feature_name: ""`, `last_run`, `last_status` (copied, default `"unknown"`), plus `migrated_from_maintainer`. Then set the maintainer `enabled: False` and `migrated_to_order` to the new order id. Insert first, disable second.
- `--dry-run`: same results, no writes. `main` prints one line per result and a total, and prints a reminder to restart the backend.

- [ ] **Step 1: Write failing tests** in `test_migrate_maintainers.py` (use `mongomock.MongoClient()["test"]`; helper builds a project and a maintainer doc). Names and assertions:
  - `test_creates_order_and_disables_maintainer`: one order exists with `cron_expr`, `project_id`, `discord_channel_id == "chan1"`, `enabled` copied, `prompt == _build_prompt(name, m).rsplit("\n\n[scheduled-order]", 1)[0]` (import `_build_prompt` from `app.routers.maintainers`), `migrated_from_maintainer == str(m["_id"])`; maintainer now `enabled is False`; result action `created`.
  - `test_skips_project_without_channel_or_missing`: two maintainers → both `skipped`, zero orders, both still `enabled is True`.
  - `test_second_run_creates_nothing`: run twice → one order total, second results all `already-migrated`.
  - `test_rerun_after_partial_failure_disables_maintainer`: order with `migrated_from_maintainer` already inserted, maintainer still enabled → after `migrate`, one order and maintainer disabled.
  - `test_disabled_maintainer_gives_disabled_order_and_sparse_docs_work`: maintainer `{ _id, project_id, name, cron_expr, enabled: False }` only → order `enabled is False`, `last_status == "unknown"`, no exception.
  - `test_dry_run_writes_nothing`: after `migrate(db, dry_run=True)` zero orders and maintainer unchanged, results say `created`.
- [ ] **Step 2:** `python -m pytest -q -p no:cacheprovider tests/test_migrate_maintainers.py` — expected: FAIL, module not found.
- [ ] **Step 3:** Implement the script (self-contained: no `app` imports, so it runs on its own like `migrate_feature_ids.py`).
- [ ] **Step 4:** Same command — expected: 6 passed. Then full backend suite — expected: only the 6 baseline failures.
- [ ] **Step 5:** Commit `feat(maintainers): script to turn maintainers into orders`.

### Task 2: Shared order list pieces and the new-order preset

**Files:**
- Create: `dashboard/frontend/src/components/orders/OrderGroups.tsx`
- Modify: `src/lib/orders.ts`, `src/lib/orders.test.ts`, `src/pages/Orders.tsx`, `src/pages/OrderPage.tsx`

**Interfaces:**
- Produces in `lib/orders.ts`:
```ts
isDirty(form: OrderForm, original?: Order, blank: OrderForm = EMPTY_FORM): boolean   // compares to formFromOrder(original) or `blank`
newOrderForm(projectId: string | null, projects: Project[]): OrderForm              // EMPTY_FORM, or pickProject(EMPTY_FORM, projectId, projects)
```
- `OrderGroups({ attention, rows, projectName, back, showProject })`: the "Needs attention" and "Upcoming" panels and row list now in `Orders.tsx` (rows link to `/orders/${id}` with `state={{ back }}`); `showProject` (default true) hides the project column. `back` is a full path such as `/orders?status=paused`.
- Navigation state changes from `{ from: search }` to `{ back: path }` everywhere it is set or read (`Orders.tsx`, `OrderPage.tsx`): `OrderPage` reads `state.back ?? "/orders"` as `listPath`.
- `OrderPage` reads `?project=` (react-router `useSearchParams`) on `/orders/new`: the starting form is `newOrderForm(preset, projects)` and "dirty" is judged against it.

- [ ] **Step 1: Write failing tests** in `orders.test.ts`:
  - `newOrderForm` with project `{project_id: "p1", discord_channel_id: "c1"}` gives `project_id "p1"` and `discord_channel_id "c1"`; with `null` equals `EMPTY_FORM`.
  - `isDirty(newOrderForm("p1", projects), undefined, newOrderForm("p1", projects))` is `false`; the same form with `name: "x"` is `true`.
- [ ] **Step 2:** `npm test` — expected: FAIL, `newOrderForm` not a function.
- [ ] **Step 3:** Implement both in `lib/orders.ts`; extract `OrderGroups` from `Orders.tsx` (move `Rows`, `RESULT_COLORS`, `headingCls`); switch `Orders.tsx` and `OrderPage.tsx` to `OrderGroups`, `state.back`, and the preset.
- [ ] **Step 4:** `npm test` (all pass) and `npm run build` (no errors). The Orders page must look and behave as before.
- [ ] **Step 5:** Commit `refactor(orders): shared order list and project preset for new orders`.

### Task 3: ORDERS tab on the project page

**Files:**
- Create: `dashboard/frontend/src/components/orders/ProjectOrders.tsx`
- Modify: `src/pages/ProjectDetail.tsx`

**Interfaces:**
- Consumes: `listOrders`, `OrderGroups`, query key `["orders"]` with `api.getOrders`.
- Produces: `ProjectOrders({ projectId }: { projectId: string })`: status select (Active default, Paused, Finished, All), `OrderGroups` with `showProject={false}` and `back` = current path + `?tab=orders`, and a "+ New Order" link to `/orders/new?project=<projectId>` with the same `back`. Empty state "NO ORDERS FOR THIS PROJECT".

- [ ] **Step 1:** In `ProjectDetail.tsx`: tab type `"maintainer"` becomes `"orders"` (label `ORDERS`), render `<ProjectOrders key={p.project_id} projectId={p.project_id} />`; remove the `MaintainerTab` import, `maintainers` state, `loadMaintainers`, the `getMaintainers` call and the `ProjectMaintainer` type import. Initial tab comes from `?tab=` when it names a valid tab. (`MaintainerTab.tsx` and the API methods stay until Stage 2.)
- [ ] **Step 2:** `npm test` and `npm run build` pass.
- [ ] **Step 3: Browser check** (build, `vite preview` with `VITE_API_URL=http://127.0.0.1:9`, Playwright with every `/api/**` route stubbed, incl. `/api/projects/<id>`, `/api/prompts`, `/api/orders`). Expected: ORDERS tab lists only that project's orders; "+ New Order" opens `/orders/new?project=...` with the project and its channel filled and no unsaved-changes prompt when leaving untouched; Back returns to the project page on the ORDERS tab; narrow width (390px) has no horizontal overflow. Stop the preview server afterwards.
- [ ] **Step 4:** Commit `feat(projects): orders tab replaces the maintainer tab`.

### GATE: stop here

Hand over to the owner: the branch name, the commands (`python migrate_maintainers_to_orders.py --dry-run`, then without the flag, from `dashboard/backend` with `MONGODB_URI` set), "restart the backend afterwards" (any order edit in the dashboard also reloads the scheduler), and the warning that maintainer posts are ignored by the bot today, so the new orders will really run. Merge and push only if they ask. **Stage 2 starts only when the owner says the migrated orders look right and no maintainer was reported as skipped** (or they have dealt with those).

---

## STAGE 2: delete (new worktree `.worktrees/retire-maintainers-delete`, branch `retire-maintainers-delete`, from the updated `main`)

### Task 4: Remove the maintainer frontend code

**Files:**
- Delete: `dashboard/frontend/src/components/MaintainerTab.tsx`
- Modify: `src/lib/api.ts` (maintainer methods and the `ProjectMaintainer` import), `src/lib/types.ts` (`ProjectMaintainer`)

- [ ] **Step 1:** Record the baselines: backend and root-level `python -m pytest -q` failures, frontend test count.
- [ ] **Step 2:** Make the removals.
- [ ] **Step 3:** `npm test` and `npm run build` pass; `grep -rni maintainer dashboard/frontend/src` prints nothing.
- [ ] **Step 4:** Commit `chore(maintainers): remove maintainer frontend code`.

### Task 5: Remove the maintainer backend, bot code and tests

**Files:**
- Delete: `dashboard/backend/app/routers/maintainers.py`, `tests/test_maintainers.py`, `tests/test_maintainer_scheduler.py`, `tests/test_activity_ttl.py`, `dashboard/backend/migrate_maintainers_to_orders.py`, `tests/test_migrate_maintainers.py`
- Modify: `app/main.py` (import and `include_router`), `app/db.py` (`project_maintainers_col`, `_ensure_activity_expires_at_index` and its call), `app/scheduler.py` (`_fire_maintainer`, the "Load maintainer jobs" block), `app/routers/activity.py` (`ttl_days` field, `expires_at`, unused `timedelta` import), `tests/test_cron_weekdays.py` (drop the maintainer monkeypatch, document and job assertion; keep the order weekday check), `discord_cogs/claude_prompt.py` (`maintainer_ttl_days`, the `[maintainer-run:N]` parse and strip; the two `lambda ttl=maintainer_ttl_days: _report_activity(... ttl_days=ttl)` become `lambda: _report_activity(...)` without `ttl_days`), `core/bridgecrew_client.py` (`ttl_days` parameter and payload), `features/project-maintainers.md` (a "Retired 2026-12-09: replaced by recurring orders" note at the top)
- Leave alone: the `[maintainer-run:...]` strings in `tests/test_ticket_dispatch.py` and `tests/test_ticket_work.py` (they prove client text cannot forge markers).

- [ ] **Step 1:** Make the removals above.
- [ ] **Step 2:** `python -c "import app.main"` from `dashboard/backend` — expected: no error. Backend `python -m pytest -q -p no:cacheprovider` — expected: only the 4 `test_auth.py` baseline failures. Root-level `python -m pytest -q` — expected: no new failures against the Task 4 baseline.
- [ ] **Step 3:** `grep -rniE "maintainer" --include=*.py --include=*.ts --include=*.tsx --include=*.sh --include=*.ps1 . ` (skipping `node_modules`, `.worktrees`, `docs/`) — expected: only the two forged-marker test files.
- [ ] **Step 4:** Commit `chore(maintainers): remove maintainer backend, bot and tests`.
