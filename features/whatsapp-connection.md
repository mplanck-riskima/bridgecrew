# whatsapp-connection

**Started:** 2026-12-06  
**Completed:** 2026-12-06  

## Summary

WhatsApp Cloud API integration that turns inbound DMs and group messages into support tickets in the dashboard backend, dispatches them to the mapped project's Discord thread for an agent to triage, and lets the agent reply (DMs directly, groups via owner-approved drafts) through bridgecrew MCP tools. Spec: `docs/superpowers/specs/2026-12-06-whatsapp-tickets-design.md`.

## Overview

Clients message a business WhatsApp number (or a group the business number belongs to). Each reporter conversation becomes a ticket tied to a project. The project's agent sees the ticket in its Discord thread, works it, and replies back to WhatsApp. Replies are echoed to Discord.

## Architecture

Meta webhook -> `POST /api/whatsapp/webhook` (`app/routers/whatsapp.py`, `app/whatsapp.py`) -> ticket create/append (`app/tickets.py`) -> debounced dispatch to the project's Discord thread (`app/ticket_dispatch.py`) -> agent in that thread -> MCP tools in `orders_mcp_server.py` (calling the dashboard `/api/tickets` routes) -> reply via the Cloud API -> echo to Discord.

## Setup

1. Create a Meta app with the WhatsApp product and a Cloud API phone number.
2. Groups require an Official Business Account (OBA). Group limits: max 8 participants, and the business cannot add members, so send the client the group invite link.
3. Configure the webhook URL `https://<dashboard-host>/api/whatsapp/webhook` with the verify token, and subscribe to `messages`.
4. Set env vars (see `.env.example`): `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_API_VERSION` (default `v21.0`).
5. Map a group or number to a project with the `map_whatsapp_channel` MCP tool (`external_id`, `kind`, `project_id`, `discord_channel_id`). The `project_id` is not validated against the projects collection: take it from `list_projects`. The first message from an unmapped sender posts one notice (once per sender id, tracked in the `whatsapp_unmapped` collection) in the main Discord channel showing the id to map; the notice is posted in the background with mentions suppressed. `list_whatsapp_channels` shows existing mappings.

## Ticket lifecycle & statuses

`backlog | new | triaged | in_progress | waiting_owner | resolved | closed`. `backlog` is used by Discord-created tickets (never auto-dispatched); see `features/discord-tickets.md`. Agents move tickets with `update_ticket` (status, note, related order id).

## Inbound message types

- Text messages create or append to a ticket.
- Image, document, video and audio messages become ticket text `[attachment: <type>]` plus the caption, if any. Media files are not downloaded.
- Stickers, reactions and other types are stored for dedupe only and never create tickets.

## Replying

- DM: sent immediately, but only within WhatsApp's 24h customer-service window; outside it the API returns 409.
- Group: replies are drafts. The owner approves them via the agent in the thread (`approve_reply_draft`, optionally with edited text, or `reject_reply_draft`). Drafts expire after 48h: approving an older draft returns 409 ("draft expired, create a new reply") and changes nothing.
- Every sent reply is echoed to Discord (mentions suppressed).
- Rate limits (in memory, per dashboard process): per ticket 5 sends per 10 minutes, and 30 sends per minute across all tickets (DM replies and draft approvals both count; every attempted send counts, whatever its outcome); per ticket 10 draft creations per 10 minutes. Excess returns 429. Rejecting a draft is never limited.

## Trust model

Group-draft approval is conversational: the agent calls `approve_reply_draft` when the owner says so in the Discord thread. Client text reaches the agent's prompt, so a client could in principle talk the agent into approving a draft. The blast radius is limited to the same group the client is already in. The owner should decide whether to add explicit Discord approval buttons later.

## Reliability behaviours

- Webhook signature (`X-Hub-Signature-256`) is verified against the app secret.
- Dedupe uses a claim/processed model with a 60s in-flight TTL; processing failure returns 500 so Meta retries.
- A 3-minute debounce merges bursts of messages into one dispatch. The prompt lists every client message since the last successful dispatch (`last_dispatched_at`), oldest first, truncated from the front so the newest survive. Later dispatches use "Follow-up on ticket <id> (status ...)" wording with a title recap.
- A failed dispatch (Discord error, or the bot id could not be resolved) is retried after 60s, 120s and 240s, then given up until the next message or restart. Skips for closed tickets or a missing channel mapping are not retried.
- On startup the dashboard schedules dispatch, in the background, for open tickets that were never dispatched or have an inbound message newer than `last_dispatched_at`. A restart can therefore re-post a prompt whose dispatch completed just before the crash.
- Inbound messages are idempotent per WhatsApp message id at the ticket level too.
- Delivery-unknown handling: when a send outcome is ambiguous the draft becomes `send_unknown` and is never retried automatically. Check WhatsApp before resending. In the MCP tools, `reply_to_ticket`/`approve_reply_draft` report `delivery_unknown: true` for a network error/timeout, an unparseable 2xx, or any 5xx (including proxy 502/504) unless the server body says `delivery_unknown: false` (the backend says so for definite failures). Send tools use a 35s client timeout.
- Client text has `[`/`]` and `@` neutralised so clients cannot forge bot markers or ping users.

## MCP tools

`list_tickets`, `get_ticket`, `update_ticket`, `reply_to_ticket`, `approve_reply_draft`, `reject_reply_draft`, `list_whatsapp_channels`, `map_whatsapp_channel`.

## Known limitations

- Message templates are not supported (no replies outside the 24h window).
- Debounce timers, retry counters and rate-limit windows are in memory (single Railway instance assumed); startup recovery re-schedules pending dispatches, but rate-limit windows reset on restart.
- Drafts stuck in `sending`/`send_unknown` need manual cleanup; there is no API/UI recovery.
- The dashboard Tickets view (`features/dashboard-tickets.md`) has no reply or draft-approval controls.
- Channel mapping `project_id` is not validated.
- Concurrent messages from the same reporter could create two tickets.
- DM replies have no idempotency guard against concurrent identical submits.

## Live verification checklist (not yet done)

No credentials existed at implementation time, so nothing was tested against Meta.

- [ ] Subscribe the webhook (GET verification passes).
- [ ] Send a DM from a test phone; confirm ticket creation, Discord dispatch, and that a reply arrives on WhatsApp.
- [ ] After OBA approval, repeat for a group (invite link, draft, owner approval).
- [ ] Verify the assumption that a group message's group id arrives as `group_id` on the message object in the live webhook payload.

## Files

- `dashboard/backend/app/whatsapp.py`
- `dashboard/backend/app/tickets.py`
- `dashboard/backend/app/ticket_dispatch.py`
- `dashboard/backend/app/routers/whatsapp.py`
- `dashboard/backend/app/routers/tickets.py`
- `orders_mcp_server.py`
- `tests/test_tickets_mcp.py`, `dashboard/backend/tests/`

## Completion summary

Client and owner feedback becomes per-project tickets that agents and the dashboard can act on. Merged into local main (merge 3935c7a); not yet pushed or deployed.

**What it does**
- WhatsApp Cloud API: a signed webhook turns DMs and group messages into tickets, with debounced dispatch into the mapped project's Discord thread. DM replies send immediately (24h window); group replies are drafts needing owner approval.
- Discord tickets: `/create-ticket` files backlog tickets (never auto-dispatched); `work_ticket` runs a ticket now or later via one-time orders (`run_at`).
- Dashboard: a Tickets page and per-project tab to change status, add notes, work or schedule a ticket, and file new ones.

**Key files**
- Backend: `dashboard/backend/app/{whatsapp,tickets,ticket_dispatch,ticket_work,order_time}.py`, `app/routers/{whatsapp,tickets,orders}.py`
- Frontend: `dashboard/frontend/src/{pages/Tickets.tsx,components/tickets/,lib/tickets.ts,lib/pacific.ts}`
- Bot/MCP: `orders_mcp_server.py`, `core/project_manager.py`, `discord_cogs/tickets.py`
- Docs: `features/whatsapp-connection.md`, `features/discord-tickets.md`, `features/dashboard-tickets.md`

**Design decisions**
- Official Cloud API only; replies can only go to the ticket's own source.
- No reply controls in the dashboard; group approval is conversational (no Discord buttons).
- Setting backlog or waiting_owner cancels a pending scheduled work order.
- The bot refreshes each project's thread id on sync; Discord and dashboard tickets prefer it.

**Open items**
- Never tested against Meta (no credentials yet); the group path also needs an Official Business Account.
- Restart the bot after deploying the dashboard.
- 6 older backend test failures (auth, maintainer scheduler) remain.
