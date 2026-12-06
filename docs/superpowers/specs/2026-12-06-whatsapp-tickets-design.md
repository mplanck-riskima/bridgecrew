# WhatsApp client feedback -> tickets -> project agent (design)

Date: 2026-12-06 · Feature: `whatsapp-connection`

## Intent and why
Clients of the owner's projects need an easy way to report what's happening with their website/product. They already live in WhatsApp. The owner creates WhatsApp groups (and clients may also DM the business number); messages become tickets in bridgecrew; the Claude agent attached to the related project triages each ticket and tells the client what it did, in WhatsApp.

## Goals
- Receive WhatsApp messages (group + DM) via the **official** WhatsApp Business Platform (Cloud API + Groups API).
- Minimal ticketing system in the dashboard backend (MongoDB), scoped per project.
- A new ticket is dispatched immediately to the project's Discord thread; the agent chooses one of: **fix in place**, **create a follow-up order**, **hold for the owner's feedback**.
- The agent can message the sender back on WhatsApp with what it did.
- The owner can query tickets per project through the existing bridgecrew MCP (alongside the orders tools).

## Non-goals
- No unofficial WhatsApp clients (Baileys/whatsapp-web.js), no joining pre-existing groups.
- No client-facing web portal, no SLA/priority engine, no multi-assignee workflow.
- No media handling beyond storing a text note that an attachment was sent (v1).

## Anti-goals (failure even if it "works")
- The agent silently messaging clients with wrong/unreviewed claims, or spamming a group.
- A leaked key letting someone read all tickets or message arbitrary numbers.
- Chatter in a group ("thanks!", "lol") flooding the ticket list.

## Constraints (from Meta's Groups API as researched 2026-12-06)
- Groups are created by the business via API; max **8 participants** incl. the business; the business cannot add members, it sends an invite link; requires an Official Business Account.
- Free-form replies to a DM are only allowed within 24h of the user's last message; otherwise an approved template is needed.
- Webhooks must be reachable publicly: the dashboard (public) receives them, the Discord bot (on a PC) does not.
- Existing dashboard: FastAPI + MongoDB; orders dispatch by posting into a Discord channel via `_dispatch_to_discord`; the bot treats such posts as scheduled orders using `[scheduled-project:<id>]` / `[order-id:<id>]` markers. Notice endpoint pattern (own API key, constant-time compare, rate limit, 503 when unset) is the model for new auth.

## Approaches considered
A. **All in the dashboard backend (chosen by owner).** One public service, reuses orders/dispatch, Mongo, MCP. Risk: dashboard becomes more critical.
B. Separate WhatsApp microservice posting tickets to the dashboard. Isolation, but extra deploy/secrets/uptime for modest traffic. Not chosen; A's ticket store/MCP carry over if we later split.
C. Bot receives webhooks directly. Bot has no public URL and restarts would drop messages. Rejected.

## Design (decided parts)
- **Webhook**: `GET/POST /api/whatsapp/webhook` in a new router, outside the JWT auth group. GET does Meta's verify-token handshake; POST verifies `X-Hub-Signature-256` (HMAC of raw body with app secret) and 200s fast. Dedupe on WhatsApp message id.
- **Routing**: a `whatsapp_channels` collection maps a WhatsApp group id or sender phone number -> `project_id`. Unmapped senders are stored but produce no ticket and no reply (owner can map later). Managed through dashboard API + MCP.
- **Tickets**: collection with `project_id, status (new|triaged|in_progress|waiting_owner|resolved|closed), title, body, reporter {name, phone}, source {group_id|dm}, whatsapp_message_ids, related_order_id, history[], timestamps`. Messages in the same open conversation by the same reporter within a window append to the existing ticket instead of creating a new one (exact window = builder's call).
- **Triage dispatch**: creating a ticket posts to the project's Discord thread a prompt containing the ticket and the three options, with `[scheduled-project:<id>]` so it bypasses the feature gate. The agent acts, then calls ticket tools to set status, record the outcome, and (optionally) reply.
- **Is-this-a-ticket**: the agent decides. Group messages that are plainly chatter get status `closed` with reason `not-a-ticket`, no reply. (The dispatch happens per ticket, so cheap pre-filtering, e.g. ignoring messages under a few characters or pure emoji, is the builder's call.)
- **Reply-back**: `POST /api/tickets/{id}/reply` sends a WhatsApp message to the ticket's source (group or DM) via the Cloud API, records it in history. Guardrails: per-ticket and global rate limit; DM outside the 24h window returns a clear error (template support is out of scope for v1); every reply is logged and also echoed to the project's Discord thread so the owner sees what the client was told.
- **MCP** (extend `orders_mcp_server.py` or a sibling in the same style): `list_tickets(project_id?, status?)`, `get_ticket`, `update_ticket(status, note, related_order_id)`, `reply_to_ticket`, `list_whatsapp_channels`, `map_whatsapp_channel`. Agents get these in project sessions, so no new transport.
- **Secrets**: `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, kept in env/vault (never read by Claude). Endpoint disabled (503) when unset.

## Left to the builder
Mongo index/schema details, ticket-merge window, pre-filter rules, prompt wording for the agent, dashboard UI for tickets (list/detail is nice-to-have, MCP is the required interface), test strategy, group creation/invite helper (owner may do this manually in Meta's tools for v1).

## Resolved after builder check
- **Auth/transport (answered by the codebase):** ticket MCP tools call the dashboard API with the existing `BRIDGECREW_API_KEY` bearer, same as `orders_mcp_server.py`. Dispatch uses `_dispatch_to_discord(project thread channel id, prompt)`; project threads are Discord channels, and the bot's existing `[scheduled-project:<id>]` handling routes them. No new bot-side transport expected; the builder confirms the marker path with a test.
- **Reply scope:** `reply_to_ticket` can only send to the ticket's own source (group or DM), never an arbitrary number. Single shared key, not per-project (call).
- **Deployment:** dashboard runs as a single Railway service (`railway.toml`); in-memory rate limits are acceptable, dedupe is persisted in Mongo (call).
- **Unmapped senders:** first message from an unmapped group/number posts a notice to the main bridgecrew channel ("unmapped WhatsApp sender: ...") so the owner can map it; no ticket, no reply (call).
- **Mapping cardinality:** a group maps to exactly one project. A DM number maps to one project in v1 (call).
- **Append behavior:** a follow-up message from the same reporter appends to the open ticket and re-dispatches to the agent only if the ticket is not `closed`, debounced (a few minutes) so a burst is one prompt (call).
- **Hold for owner:** agent sets `waiting_owner` and says so in the Discord thread; the owner answers in that thread, which is the agent's normal session, so no extra trigger is needed. A client follow-up on a `waiting_owner` ticket re-dispatches with the new message (call).

## Owner decisions (post-check)
- **Reply policy: hybrid.** Replies to a DM send immediately (still echoed into the Discord thread). Replies to a group are created as a pending draft: the agent's `reply_to_ticket` stores the draft on the ticket and posts it to the project thread with Approve / Edit / Reject controls; only on Approve does it send to the group. Pending drafts expire visibly rather than send on their own.
- **Meta setup:** the owner is setting up the WhatsApp Business account (app, verified number, OBA). The build can proceed against Meta's test number/sandbox in the meantime; group sending is verified once the OBA exists. Plan should order DM path first, group path second behind the same ticket core.

## Owner-facing calls I made (change any)
1. Agent decides what counts as a ticket (not a fixed rule).
2. Every client reply is echoed into the Discord thread.
3. DMs outside 24h can't be answered in v1 (no templates).
4. Dashboard UI is optional; MCP is the required query path.
