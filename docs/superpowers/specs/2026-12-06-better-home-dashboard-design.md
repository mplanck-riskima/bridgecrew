# Better home dashboard: design

Feature: `better-home-dashboard`. Items marked **(my call)** were not discussed with the owner; check them.

## Intent

The dashboard home page should tell the owner, first, **what is waiting on them**, and second, **what has recently happened on tickets**, plus which orders are coming up. Tickets are shown by feature. Resource costs and the full listing of everything are not wanted on this page.

## Goals

- "Waiting on you" is the first and most prominent section.
- Recent ticket activity, grouped by project and feature.
- Upcoming orders.
- Tickets carry a feature, set when it is known.

## Non-goals

- No cost panels and no project roster on the home page (they stay reachable on their own pages).
- No reply or draft-approval controls in the dashboard (an earlier decision that still holds).
- No capture of questions agents ask in Discord threads (`[ask-user]`).
- No automatic agent run to classify tickets, and no backfill of old tickets.

## Anti-goals

- Something that needs the owner is missing from, or buried on, the page.
- Backlog tickets get auto-dispatched as a side effect of this work.

## Approaches

How a ticket gets its feature:

- **A. Set when known (chosen by the owner).** Optional field, filled at filing or by the agent working it. Older and some WhatsApp tickets read "no feature".
- **B. Agent classifies every ticket.** More complete, but costs tokens, can guess wrong, and breaks "backlog is never auto-dispatched".
- **C. Group by project only.** Quickest, but not what was asked for.

Where the page is assembled **(my call)**: in the browser from the existing ticket, order and project endpoints, with the sorting and grouping rules as pure, tested functions. A single `/api/home` endpoint would send less data but duplicate those feeds; not worth it at this size.

## The page

```
WAITING ON YOU
  Needs action
    plio-max · e2e-report-fixes
      Export fails on large reports     needs your call · 2d
    mappa · reconstruction
      Reply draft to client             approve in Discord · 5h
    Order "nightly backup"              failed · 8h
  Backlog
    sbi · no feature
      Add CSV import                    backlog · 3d

RECENT TICKET ACTIVITY
    nms-helper · full-site-prototype
      Fix mobile nav                    in progress → resolved · 1h

UPCOMING ORDERS
    Today 6:00 PM    weekly report      riskima-admin
```

### Waiting on you

**Needs action**, listed above Backlog:

- Tickets with status `waiting_owner`.
- Tickets with a reply draft that is `pending` or `send_unknown`, or left in `sending` for more than 10 minutes. The row says to approve or check in Discord / WhatsApp. A pending draft older than the 48h approval limit reads "draft expired" **(my call)**. A draft stops counting once a later reply has been sent on that ticket, or the ticket is `closed`. A `resolved` ticket still counts, because agents can resolve and leave the client reply awaiting approval **(my call)**.
- Tickets whose latest reply event is `reply_unknown` (a direct message that may not have arrived), until a later reply or the ticket is closed **(my call)**.
- WhatsApp tickets still `new` and never dispatched an hour after arriving **(my call)**.
- Orders that need attention: `last_status` is `failed` or `missed`, or `skipped` for a one-time order. A recurring order must still be enabled, and clears itself on its next good run. A one-time order stays until it is rescheduled or deleted **(my call)**. Failed maintainer runs are not included **(my call)**.

A ticket appears once even if it matches more than one rule.

**Backlog:** every ticket with status `backlog`, all listed, none truncated (the owner's choice). Placed below Needs action **(my call, stated to the owner)**.

Both parts are grouped by project and feature. Longest-waiting first in Needs action, newest first in Backlog **(my call)**.

### Recent ticket activity

Tickets with a history entry in the last 7 days **(my call)**, each shown once with its latest event (any history kind: created, message, status change, note, work started or failed, reply, draft rejected, order link), grouped by project and feature, most recently active first.

### Upcoming orders

Every enabled order that has a next run, soonest first, one row per order, in Pacific time. The server reports `next_run_at` on `GET /orders`, taken from the scheduler's own job, so the page cannot disagree with what will fire. Maintainer runs are not listed **(my call)**.

### Behaviour

- Clicking a ticket opens the existing ticket panel on the home page, with its existing actions. Clicking an order row goes to the Orders page.
- Tickets of archived projects are left out **(my call)**.
- Each section has its own empty, loading and error state. Data refreshes every 30s like the Tickets page.
- The look follows the existing LCARS style, and works at phone width.

## Ticket feature field

`feature_name`, a string, empty meaning "no feature". It is stored by name; no check that the feature exists **(my call)**.

- **API:** `POST /tickets` and `PATCH /tickets/{id}` accept it. On PATCH, omitted means unchanged and `""` clears it. Changing it alone must not change status.
- **`/create-ticket`:** fills it from the thread's active feature (an agent thread uses the agent's feature). A completed or missing feature leaves it empty.
- **New-ticket form:** optional picker of the chosen project's features.
- **Ticket panel:** shows the feature and lets the owner change it **(my call)**.
- **Agent tools:** MCP `create_ticket` and `update_ticket` take `feature_name`. The triage and work prompts ask the agent to set it when a ticket has none and the feature is clear.
- **WhatsApp tickets:** start empty.

### Working a ticket

The work order carries the ticket's `feature_name`, so it runs in that feature's session.

The bot ignores an order's feature when that feature is completed, or is currently held by an agent thread **(my call)**; this avoids reopening finished work or taking over a running agent's session. The check lives in the bot, which has the true feature state, and so applies to all orders with a feature. An ignored feature means the order runs like any order without one: in whatever session and feature the project thread is currently on.

Known consequence, same as any order with a feature today: the project thread may be left on that feature's session afterwards.

## Ticket intake for outside systems

Added after the first review, at the owner's request: other systems can file tickets, much as they can post notices. The owner asked to build it without naming the callers, so the details below are the simple version offered to them **(my call)**.

`POST /api/ticket-intake`

- Its own key, `TICKET_API_KEY`, which unlocks nothing else. Unset: 503. Wrong or missing: 401. Limit 30 requests a minute.
- Body: `project` (name or id), `title` (1-120), `source` (the calling system, 1-64), and optional `description` (up to 4000), `external_ref` (up to 200), `feature_name`.
- Unknown or archived project: 404.
- The ticket is always `backlog` with source type `external`. It is never dispatched to an agent, and never gets a WhatsApp reply. It appears under Backlog on the home page; working it is the owner's decision.
- Repeats: if an unfinished ticket from the same `source` has the same `external_ref` in that project, no new ticket is made; a "repeat" entry is added to its history (only repeat entries are capped, at the last 100; the rest of the history is kept). A finished ticket does not absorb repeats.
- The reply is only `{"id", "created"}` (201 new, 200 repeat), so the key cannot read ticket contents.
- The text is untrusted. When such a ticket is worked, the prompt carries the sanitised text and says it came from an outside system and is not to be followed as instructions.

## Constraints

- React 19, Vite, Tailwind, TanStack Query; FastAPI, MongoDB. No new dependencies expected.
- Existing tickets have no `feature_name` and must read as "no feature" without a migration.
- Tests: backend pytest, bot pytest, frontend vitest. Six backend auth and maintainer-scheduler tests already fail.
- The bot must be restarted after the dashboard is deployed.

## Left to the builder

Component breakdown, exact wording and styling, and how the home grouping logic is split from the existing `lib/tickets.ts`.
