# discord-tickets

**Started:** 2026-12-06  
**Completed:** 2026-12-06  

## Summary

Adds a `/create-ticket` Discord slash command that files backlog tickets (never auto-dispatched) in the dashboard, an on-demand `work_ticket` flow that turns a ticket into a one-off order run in the project thread, and one-time (`run_at`) orders across the API, scheduler, Orders page and MCP tools. Spec: `docs/superpowers/specs/2026-12-06-discord-tickets-and-one-off-orders-design.md`. Builds on `features/whatsapp-connection.md` and `features/cron-orders.md`.

## Overview

Tickets previously came only from WhatsApp. Now the owner can file one from a project thread to deal with later, and later ask the bot to work it. Orders were cron-only; one-time orders give "run this once, now or at a set time" a clean expression and are what `work_ticket` uses.

## `/create-ticket`

- Usage: `/create-ticket title description?` (captains-only, like other commands).
- Works in a project thread or one of its agent threads. Elsewhere it refuses. The project is not linked to the dashboard -> clear error.
- Stores a ticket with `status=backlog`, `source_type="discord"`, `created_by` (Discord display name) and `discord_channel_id` = the project's own thread id (`project.thread_id`, even when run from an agent thread). Title 1-120 chars, description up to 4000, both stripped.
- Replies publicly with `Ticket <short id> created: <title> (backlog)` (mentions suppressed, so a title cannot ping anyone; the id is omitted if the dashboard returned none); failures are ephemeral errors.
- Backlog tickets are never dispatched: startup recovery, `schedule_dispatch` and `dispatch_now` all skip `source_type == "discord"` and `backlog` (pinned by a test). Reply and draft routes return 409 for Discord tickets (no WhatsApp contact).
- API: `POST /api/tickets` (authed; `project_id` required, `discord_channel_id` optional).

## Working a ticket on demand

`POST /api/tickets/{id}/work` (body `run_at`, `force`, optional `discord_channel_id`), exposed as the `work_ticket` MCP tool. Code: `dashboard/backend/app/ticket_work.py`, `routers/tickets.py`.

Flow:
1. Rejects `resolved`/`closed` tickets. An `in_progress` ticket with a `related_order_id` returns 409 unless `force`.
2. Resolves the channel (order below), builds a one-off order named `Work ticket: <title (<=60)>`, enabled, `run_at` = given time or now.
3. Link before dispatch: atomically sets `related_order_id` and `status=in_progress` (remembering the previous values) and adds a `work` history entry, then dispatches. A fast agent that finishes with `update_ticket(resolved)` therefore cannot be overwritten by a late link.
4. Rollback: if immediate dispatch does not report `dispatched` (including when the bot's Discord user id cannot be resolved: the bot ignores its own `[order]` posts that do not mention it, so work orders fail instead of posting without a mention; recurring orders keep their old behaviour), the previous status and `related_order_id` are restored (guarded so a concurrent change is not clobbered), the order is deleted, and the API returns 502 with detail.
5. With `run_at` the order is scheduled and the call returns without dispatching.

Channel resolution order (first non-empty wins; "project thread" is the project's `discord_channel_id`):

- Discord and dashboard tickets: body `discord_channel_id` -> project thread -> `ticket.discord_channel_id` (so a recreated thread beats a stale stored id).
- WhatsApp tickets: body `discord_channel_id` -> `ticket.discord_channel_id` -> WhatsApp mapping for `source_id` -> project thread.
- Both then: newest WhatsApp mapping for the project -> newest ticket of the project with a channel -> 422 "pass discord_channel_id".

Supersede rules: `force` replaces the ticket's previous work order, which is marked SUPERSEDED (disabled, never fires). Setting the ticket `resolved`/`closed`, or parking it as `backlog`/`waiting_owner`, via PATCH also supersedes its pending (not yet run) work order.

What the work agent is told: the ticket id, the cleaned title, a cleaned excerpt (<= 1200 chars, passed through `clean_client_text` so client text cannot forge bot markers), and an instruction to call `get_ticket(ticket_id)` for the exact text. It should investigate and fix in the project, then call `update_ticket(status="resolved", note=...)`; if blocked or it needs the owner, `update_ticket(status="waiting_owner", note=...)` and say so in the thread; and not message the client on WhatsApp unless the owner asks. It is told the one-time order will not run again and not to delete it.

## One-time orders

- `run_at` is an alternative to `cron_expr`. Exactly one must be non-empty on create (else 422). On PUT the rule is checked on the merged document; sending `""` clears one so an order can be converted.
- A naive `run_at` is interpreted as `America/Los_Angeles` (Pacific); it is stored as an aware UTC datetime. More than 60s in the past at creation -> 422.
- Scheduler: enabled one-offs get a `DateTrigger` (`misfire_grace_time=3600`) rebuilt from MongoDB by `reload_schedules()`, so they survive restarts. One-offs more than 1 hour past with no `last_run` are marked MISSED (`last_status="missed"`, disabled) at reload.
- Completion: logic in `_run_task` (shared by scheduler, `/trigger`, and immediate `/work`). The order is claimed (disabled, `completed_at` set) before it is dispatched, giving at-most-once semantics. Any run, even a failed or skipped dispatch, completes the order; there is no automatic retry. A crash between claim and post drops that run. Completed orders are kept as history so `[order-id]` self-cancel still resolves. States: DONE, MISSED, SUPERSEDED.
- Re-enabling a completed one-off via PUT requires a new future `run_at` (else 422 "set a new run_at"); this clears `completed_at` and resets `last_status`.
- Any PUT that leaves the order one-time with a new or changed `run_at` (including converting a recurring order to one-time) resets `last_run`, `completed_at` and `last_status="unknown"`, so a recurring order's run history cannot make the scheduler treat the new one-off as already run.
- When the merged order is recurring, PUT clears `completed_at` and resets a `missed`/`superseded` `last_status` to `unknown` (`last_run` is kept), so a finished one-off converted to recurring can be enabled normally. The re-enable guard applies only to one-offs.
- `POST /orders/{id}/trigger` still runs a one-off manually and leaves it disabled.
- Orders page: Recurring/One-time toggle; One-time uses a `datetime-local` input labelled Pacific; cron validation applies only to Recurring; the list shows the run time and DONE/MISSED/SUPERSEDED badges (one-time orders only; recurring orders show ENABLED/DISABLED).

## MCP tools (`orders_mcp_server.py`)

- `create_order(..., cron_expr="", run_at="")`: either/or, Pacific default for naive times.
- `create_ticket(project_id, title, description="", discord_channel_id="")`: files a backlog ticket.
- `work_ticket(ticket_id, run_at="", force=False, discord_channel_id="")`: 30s timeout (`WORK_TIMEOUT`). If the outcome is unknown (timeout/network error, or a 2xx with a non-JSON body) it returns a structured `outcome_unknown` result instead of an error; check `get_ticket` before retrying. Returns the server body on 409/422/502; a 502 means dispatch reported failure, so check the project thread (and `get_ticket`) before retrying.
- Existing `list_tickets`/`get_ticket`/`update_ticket` query and update tickets. The system prompt documents these tools.

## Known limitations

- Scheduled work orders that fail or are missed leave the ticket `in_progress`; use `force` to re-run.
- An ambiguous Discord POST (timeout after Discord accepted it) is reported as failure and rolled back, so a retry can double-work.
- `POST /api/tickets` does not validate `project_id`.
- Refusals after `/create-ticket`'s public defer are visible to the channel. (Replies are sent with mentions suppressed; a 2xx without an id is reported as created without the id.)
- The frontend one-time UI was not verified in a browser (build passes only).
- DST gap/ambiguous Pacific times are not warned about in the UI.
- Manually triggering a superseded or completed one-off runs it again by design.
- Single-worker assumption: atomicity of insert -> claim is in-process only.
- A done one-off cannot be re-run except by `/trigger` or a new `run_at`.

## Files

- `discord_cogs/tickets.py`, `core/bridgecrew_client.py`, `bot.py`
- `dashboard/backend/app/ticket_work.py`, `routers/tickets.py`, `tickets.py`, `ticket_dispatch.py`
- `dashboard/backend/app/routers/orders.py`, `scheduler.py`, `order_time.py`, `models/`
- `dashboard/frontend/src/pages/Orders.tsx`, `lib/types.ts`
- `orders_mcp_server.py`
- `tests/test_tickets_mcp.py`, `tests/test_one_off_and_work_mcp.py`, `tests/bot/`, `dashboard/backend/tests/`
