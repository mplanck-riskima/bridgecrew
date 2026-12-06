# Better Orders View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A compact Orders list ordered by what runs next, and a full page per order for editing.

**Architecture:** All sorting, filtering and form-to-payload logic goes in a pure, tested `lib/orders.ts`. `/orders` renders the list; `/orders/new` and `/orders/:id` render the order page. Both read the shared react-query `["orders"]` cache (there is no get-one endpoint).

**Tech Stack:** React 19, react-router 7 (`BrowserRouter`), @tanstack/react-query 5, Tailwind (lcars theme), cronstrue, vitest.

**Spec:** `docs/superpowers/specs/2026-12-06-better-orders-view-design.md`

## Global Constraints

- Frontend only. No backend changes.
- **Other agents work in `M:\bridgecrew` right now** (uncommitted backend order changes). Work in a worktree `.worktrees/better-orders-view` on branch `better-orders-view`; never switch branches or `git add -A` in the main folder.
- **Never start the dashboard backend locally:** its scheduler would fire real orders. Check the UI against stubbed `/api/` responses only.
- Times shown in Pacific (`lib/pacific.ts`). No new dependencies. No merge or push without the owner asking.
- Paths below are relative to `dashboard/frontend/`. Run `npm ci` there once in the worktree.

## Review Focus

1. The 60s background refresh while typing: unsaved edits must survive; an untouched form must show the new server values.
2. Saving after the order ran or was paused elsewhere: Save must not send `enabled` and so undo it (Task 1 test).
3. An order with no project, or a project that no longer exists: shows "—", and saving keeps the stored `project_id`.
4. An enabled order with no `next_run_at`: listed last, never dropped (Task 1 test).
5. Run now with unsaved edits would run the old prompt: the button is disabled while there are unsaved changes.

---

### Task 1: Order logic

**Files:**
- Create: `src/lib/orders.ts`, `src/lib/orders.test.ts`
- Modify: `src/lib/types.ts` (add `discord_channel_id?: string` to `Project`; the API already returns it)

**Interfaces:**
- Consumes: `troubledOrders` from `./home`, `toPacificLocal` from `./pacific`, `Order`, `Project`.
- Produces:

```ts
type StatusView = "active" | "paused" | "finished" | "all";
interface ListFilter { status: StatusView; project: string; q: string } // project "" = all, "none" = no project
interface OrderForm { name; project_id; prompt; prompt_template_id; discord_channel_id; cron_expr; run_at_local; feature_name: string; mode: "cron" | "once" }
const EMPTY_FORM: OrderForm; // mode "cron", all else ""
isOnce(o: Order): boolean
isFinished(o: Order): boolean // one-time with completed_at, or last_status missed/superseded
listOrders(orders: Order[], f: ListFilter): { attention: Order[]; rows: Order[] }
scheduleLabel(o: Order): string // "one-time", else cronstrue text, else the raw cron_expr
stateLabel(o: Order): "Done" | "Missed" | "Superseded" | "Enabled" | "Paused"
resultLabel(o: Order): string // "ok" for dispatched, "—" for unknown, else last_status
formFromOrder(o: Order): OrderForm
isDirty(form: OrderForm, original?: Order): boolean // compares to formFromOrder(original) or EMPTY_FORM
isFormValid(form: OrderForm, original: Order | undefined, minLocal: string): boolean
toCreatePayload(form: OrderForm): Parameters<typeof api.createOrder>[0]
toUpdatePayload(form: OrderForm, original: Order): Partial<Order>
pickProject(form: OrderForm, projectId: string, projects: Project[]): OrderForm
```

Rules:
- `active`: `attention` = `troubledOrders`, newest `last_run ?? run_at` first; `rows` = enabled, not finished, not in attention, by `next_run_at` ascending, missing last, ties by name.
- `paused`: not enabled and not finished, by name. `finished`: by `completed_at ?? last_run ?? run_at`, newest first. `all`: everything, same order as active `rows`. `attention` is empty outside `active`.
- `project` and `q` (case-insensitive, name or prompt) apply to both groups.
- `isFormValid` and the `run_at` handling follow today's `formValid()`/`save()` in `src/pages/Orders.tsx:119-142`.
- `toUpdatePayload` omits `enabled`, except `enabled: true` when a finished one-time order gets a new time. `toCreatePayload` sends `enabled: true`.
- `pickProject` sets `project_id`. If the new project has a channel, use it. Otherwise clear the channel only if it still equals the previous project's channel.

- [ ] **Step 1:** Create the worktree (`git worktree add .worktrees/better-orders-view -b better-orders-view`), copy the spec and this plan into it, commit them.
- [ ] **Step 2: Write failing tests** in `orders.test.ts` (follow the factory style of `home.test.ts`):

```ts
const ids = (list: Order[]) => list.map((o) => o.id);
const all = { project: "", q: "" };

it("active: soonest first, missing next run last", () => {
  const r = listOrders([cron("b", { next_run_at: null }), cron("c", { next_run_at: at(2) }), cron("a", { next_run_at: at(1) })], { ...all, status: "active" });
  expect(ids(r.rows)).toEqual(["a", "c", "b"]);
});
it("active: troubled orders only in attention", () => {
  const r = listOrders([once("m", { enabled: false, completed_at: at(-1), last_status: "missed" }), cron("f", { last_status: "failed" })], { ...all, status: "active" });
  expect(ids(r.attention).sort()).toEqual(["f", "m"]);
  expect(r.rows).toEqual([]);
});
it("splits paused from finished", () => {
  const list = [cron("p", { enabled: false }), once("d", { enabled: false, completed_at: at(-1) })];
  expect(ids(listOrders(list, { ...all, status: "paused" }).rows)).toEqual(["p"]);
  expect(ids(listOrders(list, { ...all, status: "finished" }).rows)).toEqual(["d"]);
});
it("filters by project and by prompt text", () => {
  const list = [cron("x", { project_id: "p1", prompt: "Check HEALTH" }), cron("y", { project_id: "" })];
  expect(ids(listOrders(list, { status: "all", project: "none", q: "" }).rows)).toEqual(["y"]);
  expect(ids(listOrders(list, { status: "all", project: "", q: "health" }).rows)).toEqual(["x"]);
});
it("update does not send enabled", () => {
  const o = cron("a", {});
  expect(toUpdatePayload(formFromOrder(o), o)).not.toHaveProperty("enabled");
});
it("unchanged one-time resends the stored run_at", () => {
  const o = once("a", { enabled: false, completed_at: at(-1) });
  expect(toUpdatePayload({ ...formFromOrder(o), name: "n2" }, o)).toMatchObject({ run_at: o.run_at, cron_expr: "" });
});
it("new time re-enables a finished one-time order", () => {
  const o = once("a", { enabled: false, completed_at: at(-1) });
  expect(toUpdatePayload({ ...formFromOrder(o), run_at_local: "2027-01-01T09:00" }, o)).toMatchObject({ enabled: true, run_at: "2027-01-01T09:00" });
});
it("picking a project fills or clears its thread but keeps a custom channel", () => {
  const projects = [{ project_id: "p1", discord_channel_id: "c1" }, { project_id: "p2" }] as Project[];
  const f = pickProject(EMPTY_FORM, "p1", projects);
  expect(f.discord_channel_id).toBe("c1");
  expect(pickProject(f, "p2", projects).discord_channel_id).toBe("");
  expect(pickProject({ ...f, discord_channel_id: "mine" }, "p2", projects).discord_channel_id).toBe("mine");
});
```

- [ ] **Step 3:** `npm test` — expected: FAIL, `./orders` not found.
- [ ] **Step 4:** Implement `src/lib/orders.ts`.
- [ ] **Step 5:** `npm test` — expected: all PASS.
- [ ] **Step 6:** Commit `feat(orders): list and form logic for the new orders view`.

### Task 2: List and order pages

**Files:**
- Rewrite: `src/pages/Orders.tsx` (list only)
- Create: `src/pages/OrderPage.tsx`, `src/components/orders/OrderFields.tsx`
- Modify: `src/App.tsx:28`, `src/components/home/UpcomingSection.tsx:22`, `src/components/home/WaitingSection.tsx:49`

**Interfaces:**
- Consumes: everything from Task 1; `inputCls`, `labelCls`, `primaryBtn`, `secondaryBtn` from `components/tickets/shared`; `errorDetail` from `lib/tickets`; `CronInput`.
- Produces: routes `orders`, `orders/new`, `orders/:id`; `OrderFields({ form, onChange(next: OrderForm), projects, prompts, disabled })`.

**List (`Orders.tsx`):**
- Queries `["orders"]` and `["allProjects"]`, 30s refetch; loading, error and "refresh failed" states as in `TicketList.tsx:67-115`.
- Controls: status select (Active default), project select (All projects, No project, then project names), search box, "+ New Order" link. Stored in the URL as `status`, `project`, `q`, defaults omitted, written with `replace: true`.
- Each row is one `Link` to `/orders/:id` with `state={{ from: location.search }}`: next run (`formatPacific`, or "—"), name, project name or "—", `scheduleLabel`, `resultLabel` (green ok, red failed/missed, amber skipped/superseded). In `finished`, the time column shows when it ran instead. Stacks below `sm`.
- Headings "Needs attention" and "Upcoming" only when `attention` is non-empty. Empty: "NO ORDERS ON RECORD" with none at all, else "No orders match".

**Order page (`OrderPage.tsx`):**
- Export a wrapper that keys the page by `id` so state resets between orders.
- State is `edits: OrderForm | null`; the shown form is `edits ?? (order ? formFromOrder(order) : EMPTY_FORM)`. This gives Review Focus 1 with no effects.
- Orders query uses `refetchOnMount: "always"`. Id not in the data: loading while fetching, then "Order not found" with a link to the list.
- Header: "← Orders" (to `/orders` + `state.from`), name, `stateLabel`, next run, last run and result, Run now, Pause/Enable, Delete (with `confirm`). Run now is disabled while `isDirty`, with the hint "Save to run your changes". Enable is disabled for a finished order, hint "Set a new time and save to re-enable".
- Run now's outcome and any mutation error show inline (no `alert`). Buttons disabled while a mutation is pending.
- After save or create, put the returned order into the `["orders"]` cache with `setQueryData`, clear `edits`, invalidate. Create navigates to `/orders/:id` with `replace: true`. Delete removes it from the cache and navigates to the list.
- While dirty: `beforeunload` listener, and "← Orders" / Cancel ask "Discard unsaved changes?". Cancel on an existing order discards edits and stays.

**Fields (`OrderFields.tsx`):** today's fields from `Orders.tsx:228-313`, plus a Project select calling `pickProject`. It lists non-archived projects plus the order's current one; an id with no matching project stays selected as "Unknown project". Prompt textarea: `rows={16}`, `resize-y`.

**Home:** both order links go to `/orders/${o.id}`.

- [ ] **Step 1:** Write `OrderFields.tsx` and `OrderPage.tsx`.
- [ ] **Step 2:** Rewrite `Orders.tsx`, add the routes (`orders/new` before `orders/:id`), update the Home links.
- [ ] **Step 3:** `npm test` and `npm run build` — expected: PASS, no type errors.
- [ ] **Step 4:** Check in a browser with `npm run dev` and Playwright, stubbing every `/api/**` route (about 30 mixed orders) and a session token (see `context/AuthContext.tsx`). Confirm: list at desktop and 390px width; filters survive opening an order and going back; edit, wait for a refetch, edits remain; save, create and delete send the expected requests; deleted-id link. Screenshot the list and order page.
- [ ] **Step 5:** Commit `feat(orders): compact list and full order page`.
