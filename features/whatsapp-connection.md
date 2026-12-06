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
5. Map a group or number to a project with the `map_whatsapp_channel` MCP tool (`external_id`, `kind`, `project_id`, `discord_channel_id`). A message from an unmapped sender posts a notice in the main Discord channel showing the id to map; `list_whatsapp_channels` shows existing mappings.

## Ticket lifecycle & statuses

`new | triaged | in_progress | waiting_owner | resolved | closed`. Agents move tickets with `update_ticket` (status, note, related order id).

## Replying

- DM: sent immediately, but only within WhatsApp's 24h customer-service window; outside it the API returns 409.
- Group: replies are drafts. The owner approves them via the agent in the thread (`approve_reply_draft`, optionally with edited text, or `reject_reply_draft`).
- Every sent reply is echoed to Discord.

## Reliability behaviours

- Webhook signature (`X-Hub-Signature-256`) is verified against the app secret.
- Dedupe uses a claim/processed model with a 60s in-flight TTL; processing failure returns 500 so Meta retries.
- A 3-minute debounce merges bursts of messages into one dispatch.
- Delivery-unknown handling: when a send outcome is ambiguous the draft becomes `send_unknown` and is never retried automatically. Check WhatsApp before resending.
- Client text has `[`/`]` and `@` neutralised so clients cannot forge bot markers or ping users.

## MCP tools

`list_tickets`, `get_ticket`, `update_ticket`, `reply_to_ticket`, `approve_reply_draft`, `reject_reply_draft`, `list_whatsapp_channels`, `map_whatsapp_channel`.

## Known limitations

- Message templates are not supported (no replies outside the 24h window).
- Debounce timers are in-memory and lost on dashboard restart (single Railway instance assumed).
- Drafts stuck in `sending`/`send_unknown` need manual cleanup; there is no API/UI recovery.
- No dashboard UI for tickets.
- MCP reply/approve treat a proxy 5xx (e.g. Railway 502/504) as a plain error, not delivery-unknown. Agents should check WhatsApp before retrying after any 5xx.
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
