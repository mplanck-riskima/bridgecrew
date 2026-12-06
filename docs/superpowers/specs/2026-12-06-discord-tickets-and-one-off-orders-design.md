# Discord tickets (`/create-ticket`), on-demand ticket work, and one-off orders (design)

Date: 2026-12-06 · Builds on `features/whatsapp-connection.md` (tickets, MCP tools) and the existing orders system.

## Intent and why
The owner wants to file tickets from Discord to deal with later (not only from WhatsApp), and have the bot query a ticket and fix it later by creating an order. Orders are cron-only today, so "fix it once, now or at a set time" has no clean expression; orders need a one-time schedule.

## Goals
- `/create-ticket` slash command in a project thread -> a ticket in that project, status `backlog`, **never auto-dispatched**.
- MCP tools: `create_ticket`, `work_ticket(ticket_id, run_at="")`; existing `list_tickets`/`get_ticket`/`update_ticket` already query/update tickets.
- `work_ticket` creates a one-off order built from the ticket, in the ticket's project thread, links it (`related_order_id`), marks the ticket `in_progress`, and (with no `run_at`) fires it immediately.
- Orders support a one-time `run_at` (alternative to `cron_expr`) in the API, scheduler, MCP `create_order`, and the Orders page.

## Non-goals
- No scheduled/batch ticket processing (owner chose on-demand only). No ticket UI page. No Discord buttons. No replies to Discord tickets. No change to WhatsApp ticket flow except where noted.

## Anti-goals
- A backlog ticket silently dispatched to an agent (startup recovery or debounce must never touch it).
- A one-off order firing twice, or refiring after a restart.
- Ticket/client text able to forge bot control markers in the work order prompt.

## Constraints (existing system)
- Scheduler (`dashboard/backend/app/scheduler.py`) is APScheduler `AsyncIOScheduler`, tz `America/Los_Angeles`; `reload_schedules()` removes all jobs and rebuilds from MongoDB (so DB-stored one-offs survive restarts); `_fire_task` loads the order and calls `routers/orders._run_task`, which builds the `<@bot> prompt\n\n[order]...[scheduled-project:..][order-id:..]` message and posts it via `_dispatch_to_discord` to `discord_channel_id`.
- Orders: `POST/PUT/DELETE /api/orders`, `POST /api/orders/{id}/trigger`; frontend `dashboard/frontend/src/pages/Orders.tsx` + `lib/types.ts` (`Order`); MCP `orders_mcp_server.py`.
- Tickets (merged): `app/models/ticket.py`, `app/tickets.py`, `app/routers/tickets.py`, `app/ticket_dispatch.py` (`tickets_needing_dispatch`, `recover_pending_dispatches`), `clean_client_text` sanitiser. `source_type` is currently `Literal["group","dm"]`; reply routes assume a WhatsApp source.
- Bot: slash commands live in cogs under `discord_cogs/` (see `agents.py`: `_resolve_project(channel)` returns `(project, project_dir)` for project/agent threads; `load_project_state(project_dir)["bridgecrew_project_id"]` is the dashboard project id; `@captains_only()` gate; `core/bridgecrew_client.py` is the dashboard HTTP client, no-op when disabled). Cogs are loaded in `bot.py`.

## Design (decided)

### One-off orders
- `OrderCreate`/`OrderUpdate`: `cron_expr` becomes optional; new optional `run_at` (ISO 8601 string). Exactly one of `cron_expr` / `run_at` must be non-empty on create (else 422); `run_at` and `cron_expr` cannot both be set on update. A naive `run_at` is interpreted as `America/Los_Angeles`; stored normalised as an aware UTC datetime; a `run_at` more than 60s in the past at creation -> 422.
- Scheduler: for enabled orders with `run_at`, `reload_schedules()` adds a `DateTrigger(run_date=run_at)` job (`misfire_grace_time=3600`). A one-off whose `run_at` is more than 1 hour past with `last_run` unset is marked `last_status="missed"`, `enabled=False` at reload. Cron orders unchanged.
- After a one-off order is run (by the scheduler **or** `POST /orders/{id}/trigger`) it is set `enabled=False` with `completed_at` set; it is kept as history (not deleted, so the existing `[order-id]` self-cancel still resolves). A disabled one-off never fires again; re-enabling is the owner's explicit act.
- Serialisation includes `run_at` (ISO UTC) and `completed_at`.
- Frontend: Orders form gets a Recurring/One-time toggle; One-time shows a `datetime-local` input (interpreted as Pacific, label says so); cron validation applies only to Recurring; list shows the run time and "DONE"/"MISSED" for finished one-offs. `Order` type gains `run_at?: string | null`, `completed_at?: string | null`, `cron_expr` may be `""`.
- MCP `create_order`: `cron_expr` default `""`, new `run_at: str = ""`; docstring explains the either/or and Pacific default.

### Discord-origin tickets
- Model: `source_type` gains `"discord"`; `TicketStatus` gains `BACKLOG = "backlog"`; ticket doc gains `discord_channel_id: str = ""` (the project thread to run work in) and `created_by: str = ""` (Discord user display name).
- `POST /api/tickets` (authed): body `{project_id, title, description="", discord_channel_id, reporter_name=""}`; creates a ticket with `status=backlog`, `source_type="discord"`, `source_id=<discord_channel_id>`, `last_inbound_at`=now, history entry kind `created`; returns the serialised ticket. Title 1-120 chars, description <= 4000; both stripped; `project_id` and `discord_channel_id` required (422).
- `tickets_needing_dispatch()` (startup recovery) and `schedule_dispatch`/`dispatch_now` must **never** dispatch tickets with `source_type == "discord"` or status `backlog`. A test pins this.
- Reply/draft routes (`/reply`, `/drafts/*/approve|reject`) return 409 "Discord-created tickets have no WhatsApp contact" for `source_type == "discord"`.
- Bot: new cog `discord_cogs/tickets.py` with `/create-ticket title description?` (captains-only like other commands, `@app_commands.describe`); in a project thread or one of its agent threads it resolves the project (as `agents.py` does), reads `bridgecrew_project_id` from project state (error message if the project isn't linked to the dashboard), uses the **project's own thread id** as `discord_channel_id`, calls new `core/bridgecrew_client.create_ticket(project_id, title, description, discord_channel_id, reporter_name) -> dict | None`, and replies with `Ticket <short id> created: <title> (backlog)`; failures reply with a clear ephemeral error. Outside a project thread it refuses (like `/spawn-agent`). Register the cog in `bot.py`.

### Working a ticket on demand
- `POST /api/tickets/{id}/work` (authed), body `{run_at: str = ""}`. Works for any ticket (WhatsApp or Discord) whose status is not `resolved`/`closed`. Channel = `ticket.discord_channel_id`, else the WhatsApp channel mapping (`resolve_channel(source_id)["discord_channel_id"]`); neither -> 422.
- If the ticket already has `related_order_id` and status `in_progress` -> 409 (already being worked) unless body `force: true`.
- Builds a one-off order: name `Work ticket: <title (<=60)>`, `project_id`, `discord_channel_id`, `run_at` = given time or now, `enabled=True`, prompt = built from the ticket (ticket id, title, description/messages cleaned with `clean_client_text`, instructions below). Prompt instructions: investigate and fix in the project; when done call `update_ticket(status="resolved", note=<what changed>)`; if blocked or it needs the owner, call `update_ticket(status="waiting_owner", note=<why>)` and say so in the thread; do not message the client on WhatsApp unless the owner asks.
- Immediate (no `run_at`): run the order synchronously through `_run_task`; if dispatch status is not `dispatched`, delete the order, leave the ticket untouched, return 502 with detail. On success (or when scheduled for later): set ticket `related_order_id`, status `in_progress`, history entry kind `work` with the order id and time; return `{"order_id", "ticket"..., "scheduled_for"}`.
- MCP: `create_ticket(project_id, title, description="", discord_channel_id="")` (for the bot filing a ticket; `discord_channel_id` defaults to empty -> the API requires it, so the tool docstring says to pass the project's thread; alternatively the dashboard falls back to nothing — builder's call: the tool should fail clearly), `work_ticket(ticket_id, run_at="", force=False)`; both return the server body even on 409/422/502 (reuse the `_api_with_body` helper, no delivery-unknown mapping because nothing is sent to clients).

## Approaches considered
- One-off orders: (A) `run_at` on orders [chosen]; (B) separate collection (splits UI/MCP); (C) cron with exact date + self-delete (refires yearly if delete fails).
- Working a ticket: (A) server-side `work` endpoint [chosen]; (B) agent composes `create_order` itself (prompt drift, link forgotten).
- Backlog gating: new `backlog` status + explicit exclusion [chosen] vs overloading `new` (recovery would dispatch it).

## Left to the builder
Exact validation messages, datetime parsing helper placement, test layout, frontend styling, short-id format in the Discord reply (first 6-8 chars of the ticket id is fine), whether to expose `created_by` in MCP output.

## Resolved after builder check (calls made; owner may veto)
1. **Work-order prompt text:** contains the ticket id, title (cleaned), a cleaned excerpt of the description/messages (<= 1200 chars), and an instruction to call `get_ticket(ticket_id)` for the exact, unmodified text (sanitiser mangles `[`/`]`, which hurts code snippets). Sanitised inline text keeps client text from forging bot markers.
2. **Link before dispatch:** `/work` first atomically sets `related_order_id` + `status=in_progress` (remembering the previous status), then dispatches. If dispatch fails it restores the previous status/`related_order_id`, deletes the order, and returns 502. A fast agent finishing with `update_ticket(resolved)` therefore can't be overwritten.
3. **One-off completion:** logic lives in `_run_task` (shared by scheduler, `/trigger` and `/work` immediate). Any run of a one-off, including `failed`/`skipped` dispatch, sets `enabled=False`, `completed_at=now`, `last_status` = the dispatch status. No automatic retry (avoids double-posting); owner can `/trigger` again.
4. **Trigger/PUT on completed one-offs:** `POST /orders/{id}/trigger` still runs it (manual, explicit) and leaves it disabled. `PUT` enabling a completed one-off requires a new `run_at` in the future (else 422 "set a new run_at"); doing so clears `completed_at` and resets `last_status="unknown"`.
5. **Scheduled `/work` that later fails/misses:** the ticket stays `in_progress`; `work_ticket(force=true)` re-runs. No automatic recovery (documented limitation).
6. **Channel resolution for `/work`:** body `discord_channel_id` (optional) -> `ticket.discord_channel_id` -> WhatsApp mapping for `source_id` -> most recent `whatsapp_channels` mapping or ticket for the same `project_id` that has a `discord_channel_id` -> else 422 "pass discord_channel_id". `POST /api/tickets` therefore makes `discord_channel_id` OPTIONAL (empty allowed); `/create-ticket` always supplies it. MCP `create_ticket` and `work_ticket` both accept an optional `discord_channel_id`.
7. **Agent threads:** `/create-ticket` uses `project.thread_id` from the resolved project object (not the agent thread id).
8. **PUT validation:** evaluated on the merged document (existing + patch); sending `""` for one of `cron_expr`/`run_at` clears it, allowing conversion; the merged result must have exactly one non-empty.
