# Dashboard Tickets View — Design

## Intent
Tickets now arrive from WhatsApp and Discord, but the only way to see or work them is through an agent.
The owner wants a dashboard view of tickets organised by project, and wants to **act** on them there.

## Goals
- See every ticket, grouped by project, with enough detail to decide what to do.
- Change status, add notes, work a ticket now or later, and file a new ticket.

## Non-goals
- Replying to WhatsApp clients, or approving/editing/rejecting reply drafts. That stays with the agent and the approval flow.
- WhatsApp channel mapping UI.
- Editing a ticket's title or body, deleting tickets, moving a ticket between projects.
- Real-time push, pagination, search.

## Anti-goals
- A reply or send control in the dashboard. (Builder's-check call: an agent started by "Work now" keeps today's rules — its prompt says not to message the client unless the owner asks. No new server-side block.)
- "Work now" failing for an ordinary project because the dashboard doesn't know its thread.

## Constraints
- Built on the `discord-tickets` branch; the two ship together.
- Existing stack: React 19, react-router, Tailwind (LCARS theme), `lib/api.ts` / `lib/types.ts`. All routes behind existing auth.
- All times are entered and shown in Pacific, as the Orders page does.

## Approaches
- **A. Group in the browser (chosen).** Use `GET /api/tickets` + `GET /api/projects`. No new endpoint; fine at current volume.
- **B. `GET /api/tickets/by-project`.** More efficient, but adds API surface before it is needed.

## Frontend

### Tickets page (`/tickets`)
- Nav item `TICKETS` / "Tickets" (desktop sidebar and mobile bar), after Orders.
- One collapsible section per project that has tickets, with a count per status. Sections with the most recently updated ticket come first.
- Tickets whose `project_id` matches no project go in an "Unknown project" section; they are never hidden. Archived projects' tickets show under their project name (fetch with `include_archived=true`).
- Status filter across all seven statuses plus "Open" (everything except resolved and closed). Default: Open.
- Row: title, status, source (WhatsApp group / WhatsApp DM / Discord / Dashboard), reporter, age, linked order.
- Refreshes every 30 seconds. A failed refresh keeps the last data and shows an error banner.

### Detail panel
Body, history (oldest first), reply drafts (read-only, with their status), linked order (name, last status, scheduled time).
Client-supplied text is rendered as plain text, never as HTML or markdown.

### Actions
| Action | Call | Notes |
|---|---|---|
| Change status (+ optional note) | `PATCH /api/tickets/{id}` `{status, note}` | Resolving/closing already cancels a pending work order; backlog and waiting_owner now do too. |
| Add note | `PATCH /api/tickets/{id}` `{note}` | |
| Work now | `POST /api/tickets/{id}/work` | Hidden for resolved/closed. |
| Schedule work… | same, `{run_at}` | Pacific wall-clock, sent without offset. Must be in the future. |
| Force re-run / Reschedule | same, `{force: true}` (+ `run_at`) | Replace Work now / Schedule work… when in progress with a linked order; confirm first. |
| New ticket | `POST /api/tickets` | Project (required), title (≤120), description (≤4000); `reporter_name: "dashboard"`. Starts in backlog. |

- Tickets of archived projects can have status and notes changed, but get no work actions and no New ticket (UI only).
- Buttons are disabled while their request is in flight.
- Server errors (409, 422, 502) are shown with the server's `detail` text, and the data is refetched.

### Project detail
A "Tickets" tab showing the same list, filter, panel and actions for that project only; New ticket preselects it.

## Backend and bot
1. **Project thread kept current.** Projects already have `discord_channel_id`, written by the bot once, on a project's first prompt. `sync_projects` (startup and `/sync-projects`) also writes it, with the project's current thread id (the first-prompt write uses the project thread id too), so never-prompted and recreated threads are covered. Failures are logged and do not break the sync. Archived projects are left alone.
2. **Work channel fallback.** `resolve_work_channel` order:
   - Discord and dashboard tickets: override → **project's `discord_channel_id`** → ticket's channel → newest project mapping → newest ticket channel. The project thread wins so a recreated thread doesn't leave the ticket pointing at a dead one.
   - WhatsApp tickets: override → ticket's channel → mapping for its source → **project's `discord_channel_id`** → newest project mapping → newest ticket channel. A mapping is a deliberate choice, so it stays ahead; a stale mapping is fixed by re-mapping.
3. **Dashboard-filed tickets.** `POST /api/tickets` leaves `discord_channel_id` empty when none is given; the fallback above resolves it at work time, so a recreated thread is not pinned to a stale id.
4. **Cancel pending work on park.** `PATCH` to `backlog` or `waiting_owner` supersedes a not-yet-run work order, as resolve/close do.
5. **Timestamps.** Ticket responses serialise datetimes (including those in `history` and `reply_drafts`) with a `Z` suffix. Today they are naive UTC, which a browser reads as local time.

## Testing
- Backend (pytest + mongomock): fallback order, park-cancels-order, timestamp serialisation.
- Bot (pytest): sync writes the thread id; a dashboard failure doesn't break sync.
- Frontend: add `vitest` (dev dependency) for the pure logic — grouping, filtering, source label, which work action is offered. UI is checked by `npm run build` and a browser pass.

## Left to the builder
Component breakdown, layout details within the LCARS style, react-query versus local state.
