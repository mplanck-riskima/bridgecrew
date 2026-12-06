# WhatsApp Connection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Clients message the owner's WhatsApp Business number/groups; messages become per-project tickets that are dispatched to the project's Discord agent, which can triage them and reply to the client via WhatsApp (DMs immediately, groups after owner approval).

**Architecture:** All server code lives in the dashboard backend (`dashboard/backend/app`). A public webhook router receives Meta events, a ticket store (MongoDB) holds tickets/channel mappings/reply drafts, and a dispatcher posts a `[order]`-marked prompt into the project's Discord thread using the existing `_dispatch_to_discord`. Agents use new tools in `orders_mcp_server.py`, which call the dashboard API with `BRIDGECREW_API_KEY`.

**Tech Stack:** FastAPI, PyMongo, httpx, pydantic-settings, pytest + FastAPI `TestClient`, `mongomock` (new test-only dependency, added to `dashboard/backend/requirements.txt` since pytest lives there).

**Spec:** `docs/superpowers/specs/2026-12-06-whatsapp-tickets-design.md`

## Global Constraints
- Official WhatsApp Business Cloud API + Groups API only; no unofficial clients.
- Groups: max 8 participants; business cannot add members; group send requires Official Business Account.
- DM free-form replies only within 24h of the sender's last inbound message; otherwise HTTP 409 (no templates in v1).
- Webhook outside `require_auth`; POST must verify `X-Hub-Signature-256` (HMAC-SHA256 of raw body with `WHATSAPP_APP_SECRET`) using `hmac.compare_digest`; respond 200 quickly.
- Env vars: `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` (plus `WHATSAPP_API_VERSION`, default `v21.0`). Webhook returns 503 when `WHATSAPP_APP_SECRET` is unset.
- Ticket statuses: `new|triaged|in_progress|waiting_owner|resolved|closed`.
- Ticket/draft/channel API routes live under `/api` behind `require_auth` (same as orders); MCP uses the shared `BRIDGECREW_API_KEY`.
- Replies may only go to the ticket's own source (group id or DM phone), never an arbitrary number.
- Never read `.env`; secrets go through the vault.

## Review Focus
- Duplicate webhook delivery of the same WhatsApp message id -> exactly one ticket/append (Task 4).
- Message with a bad/missing signature -> 401, nothing stored (Task 4).
- Non-text message (image/sticker) or emoji-only text -> stored, no ticket, no dispatch (Task 4).
- Burst of 5 messages from one reporter -> one ticket, one dispatch after the debounce (Task 5).
- Group reply attempted without approval -> not sent; reject after approve or double approve -> 409, sent once (Task 6).
- DM reply >24h after last inbound -> 409 with clear message, nothing sent (Task 6).

---

### Task 1: Config, collections, models

**Files:**
- Modify: `dashboard/backend/app/config.py` (add the five `WHATSAPP_*` settings, default `""`; `WHATSAPP_API_VERSION="v21.0"`)
- Modify: `dashboard/backend/app/db.py` (add `tickets_col()`, `whatsapp_channels_col()`, `whatsapp_messages_col()`; indexes: `whatsapp_messages.wa_message_id` unique, `tickets (project_id, status)`, `whatsapp_channels.external_id` unique)
- Create: `dashboard/backend/app/models/ticket.py` (`TicketStatus` StrEnum, `Reporter`, `Ticket`, `ReplyDraft`, `HistoryEntry` pydantic models matching the spec's ticket fields; `ReplyDraft{id,text,status: pending|approved|rejected|sent, created_at}`)
- Modify: `dashboard/backend/requirements.txt` (add `mongomock>=4.1.0`)
- Modify: `dashboard/backend/tests/conftest.py` (add fixture `mongo` that monkeypatches the three accessor functions in `app.db` **and** every router module that imports them to return `mongomock` collections)
- Test: `dashboard/backend/tests/test_ticket_models.py`

**Interfaces:**
- Produces: `TicketStatus`, `Ticket`, `ReplyDraft` (models); `tickets_col()`, `whatsapp_channels_col()`, `whatsapp_messages_col()`; pytest fixture `mongo`; settings fields above.

- [ ] **Step 1:** Write `test_ticket_models.py::test_ticket_defaults_to_new_with_empty_history` (asserts `Ticket(project_id="p", title="t", body="b", reporter=Reporter(phone="1"), source_type="dm", source_id="1").status == "new"` and `history == []`) and `test_status_values` (asserts exactly the six statuses above).
- [ ] **Step 2:** Run `pytest dashboard/backend/tests/test_ticket_models.py -v`; expect FAIL (import error).
- [ ] **Step 3:** Implement the models, settings, accessors, `mongo` fixture, requirements line.
- [ ] **Step 4:** Run the test file and `pytest dashboard/backend/tests -q`; expect all PASS.
- [ ] **Step 5:** Commit `feat(whatsapp): config, collections and ticket models`.

### Task 2: WhatsApp client + signature check

**Files:**
- Create: `dashboard/backend/app/whatsapp.py`
- Test: `dashboard/backend/tests/test_whatsapp_client.py`

**Interfaces:**
- Produces:
  - `verify_signature(raw_body: bytes, header: str | None) -> bool`
  - `async send_text(*, to: str, text: str, is_group: bool) -> str` returns the sent WhatsApp message id; raises `WhatsAppSendError(status: int, detail: str)`.
  - `class WhatsAppSendError(Exception)`

- [ ] **Step 1:** Tests: `test_verify_signature_accepts_valid_hmac`, `test_verify_signature_rejects_bad_or_missing_header`, `test_send_text_dm_payload` (patches `app.whatsapp.httpx.AsyncClient` as `test_notice.py` does; asserts POST to `https://graph.facebook.com/v21.0/<phone_number_id>/messages`, bearer token header, JSON `{"messaging_product":"whatsapp","recipient_type":"individual","to":"1555","type":"text","text":{"body":"hi"}}`), `test_send_text_group_uses_recipient_type_group`, `test_send_text_raises_on_http_error`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement per the signatures; header format is `sha256=<hexdigest>`.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat(whatsapp): Cloud API client and signature verification`.

### Task 3: Ticket store + channel mapping + ticket API

**Files:**
- Create: `dashboard/backend/app/tickets.py` (store logic, no HTTP)
- Create: `dashboard/backend/app/routers/tickets.py` (`/tickets`, `/whatsapp/channels`)
- Modify: `dashboard/backend/app/main.py` (include router behind `_auth`)
- Test: `dashboard/backend/tests/test_tickets_store.py`, `dashboard/backend/tests/test_tickets_api.py`

**Interfaces:**
- Produces (`app/tickets.py`):
  - `resolve_channel(external_id: str) -> dict | None` (doc has `external_id`, `kind: "group"|"dm"`, `project_id`, `discord_channel_id`)
  - `upsert_channel(external_id: str, kind: str, project_id: str, discord_channel_id: str) -> dict`
  - `find_open_ticket(project_id: str, source_id: str, reporter_phone: str, now: datetime) -> dict | None` (status not in `resolved|closed`, last inbound within `MERGE_WINDOW = timedelta(minutes=30)`)
  - `create_ticket(...) -> dict`, `append_message(ticket_id: str, text: str, wa_message_id: str, at: datetime) -> dict` (updates `last_inbound_at`, pushes history)
  - `set_status(ticket_id: str, status: TicketStatus, note: str = "", related_order_id: str = "") -> dict` (appends history; 404 helper `TicketNotFound`)
- Produces (HTTP): `GET /api/tickets?project_id=&status=`, `GET /api/tickets/{id}`, `PATCH /api/tickets/{id}` body `{status?, note?, related_order_id?}`, `GET/PUT /api/whatsapp/channels` (PUT body `{external_id, kind, project_id, discord_channel_id}`), serialized with `id` like orders' `_serialize`.

- [ ] **Step 1:** Store tests (using `mongo` fixture): `test_find_open_ticket_matches_within_window`, `test_find_open_ticket_ignores_closed_and_stale`, `test_set_status_appends_history_with_note`, `test_upsert_channel_is_idempotent`. API tests: `test_list_tickets_filters_by_project_and_status`, `test_patch_ticket_unknown_id_404`, `test_endpoints_require_auth` (401 without bearer; reuse how `test_maintainers.py` authenticates).
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement store and router; invalid ObjectId -> 404.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat(whatsapp): ticket store, channel mapping and ticket API`.

### Task 4: Webhook ingestion

**Files:**
- Create: `dashboard/backend/app/routers/whatsapp.py` (`GET /whatsapp/webhook`, `POST /whatsapp/webhook`)
- Modify: `dashboard/backend/app/main.py` (include **outside** `_auth`, like notice)
- Test: `dashboard/backend/tests/test_whatsapp_webhook.py`

**Interfaces:**
- Consumes: `verify_signature`, `resolve_channel`, `find_open_ticket`, `create_ticket`, `append_message`, `whatsapp_messages_col`, and Task 5's `schedule_dispatch(ticket_id: str) -> None` (for this task, call it through a module-level name so tests can patch `app.routers.whatsapp.schedule_dispatch`).
- Produces: `parse_events(payload: dict) -> list[InboundMessage]` where `InboundMessage(wa_message_id, external_id, kind, sender_phone, sender_name, text | None, timestamp)`; `external_id` is the group id for group messages (the `group_id` field of Meta's Groups webhook; verify against current docs and the test number) else the sender phone.

- [ ] **Step 1:** Tests with a signed payload helper: `test_get_verify_echoes_challenge_with_correct_token_else_403`; `test_post_bad_signature_401_and_nothing_stored`; `test_post_503_when_app_secret_unset`; `test_text_dm_creates_ticket_and_schedules_dispatch`; `test_duplicate_message_id_creates_one_ticket`; `test_second_message_appends_to_open_ticket_and_schedules`; `test_unmapped_sender_stores_message_posts_notice_no_ticket` (patches the Discord post; notice goes to `settings.DISCORD_CHANNEL_ID` and text starts `unmapped WhatsApp sender:`); `test_non_text_and_emoji_only_store_without_ticket`; `test_closed_ticket_not_redispatched_new_ticket_created`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement: read raw body first (`await request.body()`), verify, parse, per message: dedupe by inserting `wa_message_id` into `whatsapp_messages` (unique index; `DuplicateKeyError` -> skip), route, create/append, schedule dispatch. Always return `{"status":"ok"}` 200 after a valid signature, even if individual messages were skipped. Ticket title = first 80 chars of text.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat(whatsapp): signed webhook ingestion`.

### Task 5: Triage dispatch with debounce

**Files:**
- Create: `dashboard/backend/app/ticket_dispatch.py`
- Modify: `dashboard/backend/app/routers/whatsapp.py` (import `schedule_dispatch`)
- Test: `dashboard/backend/tests/test_ticket_dispatch.py`

**Interfaces:**
- Consumes: `app.routers.orders._dispatch_to_discord`, `_get_bot_id`; `resolve_channel` / ticket docs.
- Produces: `DEBOUNCE_SECONDS = 180`; `build_prompt(ticket: dict, bot_id: str) -> str`; `schedule_dispatch(ticket_id: str) -> None` (sync entry callable from async handlers; keeps one pending `asyncio` task per ticket id, a new call within the debounce replaces the timer; first dispatch for a `new` ticket also waits the debounce so a burst is one prompt); `async dispatch_now(ticket_id: str) -> str` returns the `_dispatch_to_discord` status and sets ticket status `triaged` only if it was `new`.
- Prompt text: `<@bot_id> New client ticket <id> ...` containing ticket id, reporter, full message text, the three options (fix in place / create follow-up order via `create_order` / hold -> `update_ticket(status="waiting_owner")` and say so in the thread), the rule that group replies are drafts needing owner approval, and trailing markers `\n\n[order]\n[scheduled-project:<project_id>]` so the bot's existing order handling accepts it. Target channel = mapping's `discord_channel_id`.

- [ ] **Step 1:** Tests: `test_build_prompt_contains_ticket_id_text_and_markers`, `test_dispatch_now_posts_to_mapped_thread_and_marks_triaged` (patch `_dispatch_to_discord`), `test_burst_dispatches_once` (patch `DEBOUNCE_SECONDS` to ~0.05, call `schedule_dispatch` 5 times, await, assert one dispatch), `test_dispatch_skipped_when_ticket_closed`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat(whatsapp): debounced ticket dispatch to project thread`.

### Task 6: Replies, drafts and approval

**Files:**
- Modify: `dashboard/backend/app/routers/tickets.py` (add routes below)
- Modify: `dashboard/backend/app/tickets.py` (draft helpers)
- Test: `dashboard/backend/tests/test_ticket_replies.py`

**Interfaces:**
- Consumes: `send_text`, `_dispatch_to_discord`, ticket store.
- Produces (HTTP, behind auth):
  - `POST /api/tickets/{id}/reply` body `{text}`. DM source: enforce 24h window against `last_inbound_at` (409 otherwise), send immediately, append history, echo `📤 Sent to <phone>: <text>` to the project's mapped thread, return `{"status":"sent"}`. Group source: store draft with status `pending`, post to the thread `📝 Draft reply for ticket <id> (draft <draft_id>): <text>` followed by "Reply here to approve, edit or reject", return `{"status":"pending","draft_id":...}`; nothing sent.
  - `POST /api/tickets/{id}/drafts/{draft_id}/approve` (optional body `{text}` to edit) sends once; `.../reject` marks rejected. Non-pending draft -> 409.
- Owner interaction is conversational: the owner tells the agent in the thread to approve/edit/reject and the agent calls these routes via MCP (a deliberate simplification of "buttons" in the spec; no bot-side code).
- **Call to confirm with owner at review:** Discord buttons are deferred.

- [ ] **Step 1:** Tests (patch `send_text` and the Discord post): `test_dm_reply_sends_and_echoes`, `test_dm_reply_after_24h_409_and_not_sent`, `test_group_reply_creates_pending_draft_and_does_not_send`, `test_approve_sends_once_and_second_approve_409`, `test_approve_with_edited_text_sends_edited`, `test_reject_then_approve_409`, `test_send_failure_keeps_draft_pending_and_returns_502`.
- [ ] **Step 2:** Run; expect FAIL.
- [ ] **Step 3:** Implement. The destination always comes from the ticket's `source_id`/`source_type`, never from the request body.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat(whatsapp): ticket replies with group draft approval`.

### Task 7: MCP tools

**Files:**
- Modify: `orders_mcp_server.py` (tools only; reuse `_api`)
- Test: `tests/test_tickets_mcp.py` (patch `orders_mcp_server._api`, assert method/path/json)

**Interfaces:**
- Produces tools: `list_tickets(project_id: str = "", status: str = "") -> list[dict]`, `get_ticket(ticket_id: str) -> dict`, `update_ticket(ticket_id: str, status: str = "", note: str = "", related_order_id: str = "") -> dict`, `reply_to_ticket(ticket_id: str, text: str) -> dict`, `approve_reply_draft(ticket_id: str, draft_id: str, text: str = "") -> dict`, `reject_reply_draft(ticket_id: str, draft_id: str) -> dict`, `list_whatsapp_channels() -> list[dict]`, `map_whatsapp_channel(external_id: str, kind: str, project_id: str, discord_channel_id: str) -> dict`. Docstrings tell the agent group replies need owner approval and to never invent fixes.

- [ ] **Step 1:** One test per tool asserting the `_api` call (e.g. `list_tickets("p1","new")` -> `("get","/api/tickets", params={"project_id":"p1","status":"new"})`; empty filters omitted).
- [ ] **Step 2:** Run `pytest tests/test_tickets_mcp.py -v`; expect FAIL.
- [ ] **Step 3:** Implement tools.
- [ ] **Step 4:** Run; expect PASS.
- [ ] **Step 5:** Commit `feat(whatsapp): ticket tools in bridgecrew MCP`.

### Task 8: Docs, env, and live check

**Files:**
- Modify: `.env.example` (four `WHATSAPP_*` placeholders + version)
- Create: `features/whatsapp-connection.md` (Summary, setup steps for Meta app/webhook URL `https://<dashboard-host>/api/whatsapp/webhook`, env vars, owner flow incl. creating a group and mapping it)
- Modify: `CLAUDE.md` (add the feature bullet in the Features list)
- Modify: `dashboard/backend/tests/` full run

- [ ] **Step 1:** Run `pytest dashboard/backend/tests tests/test_tickets_mcp.py -q`; expect all PASS.
- [ ] **Step 2:** Write the docs above.
- [ ] **Step 3:** Live check against Meta's test number once the owner supplies credentials through the vault (not before): subscribe webhook, send a DM, confirm ticket + Discord dispatch + reply; group path deferred until the OBA is approved.
- [ ] **Step 4:** Commit `docs(whatsapp): feature doc, env example, CLAUDE.md entry`.
