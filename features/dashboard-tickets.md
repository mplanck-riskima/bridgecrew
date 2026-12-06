# dashboard-tickets

**Started:** 2026-12-06  
**Completed:** 2026-12-06  

## Summary

A dashboard view of tickets (from WhatsApp, Discord or the dashboard itself), organised by project, where the owner can act on them: a `/tickets` page and a "Tickets" tab on each project. Spec: `docs/superpowers/specs/2026-12-06-dashboard-tickets-view-design.md`. Builds on `features/discord-tickets.md` and `features/whatsapp-connection.md`.

## Views

- `/tickets` (nav item after Orders): one collapsible section per project with tickets, with a count per status; the section with the most recently updated ticket comes first. Tickets matching no project go under "Unknown project"; archived projects are labelled ARCHIVED.
- Project page -> "Tickets" tab: the same list, filter, panel and actions for that project only; New ticket preselects it.
- Status filter: "Open" (default, everything except resolved/closed) or any one status.
- Rows show title, status, source (WhatsApp group / WhatsApp DM / Discord / Dashboard), reporter, age and linked order.
- Detail panel: description, actions, history (oldest first) and read-only reply drafts. Client-supplied text is rendered as plain text only.
- Refreshes every 30 s; a failed refresh keeps the last data and shows a banner.

## Actions

- Change status (with optional note) or add a note. `resolved`, `closed`, `backlog` and `waiting_owner` cancel a pending work order.
- Work now, or Schedule work (Pacific time). Hidden for resolved/closed tickets. An `in_progress` ticket with a linked order offers Force re-run / Reschedule instead, after a confirmation.
- New ticket: project, title (<= 120), description (<= 4000); starts in backlog with reporter "dashboard".
- Tickets of archived projects can have status and notes changed, but get no work actions and no New ticket (UI only; the API does not enforce it).
- Server errors show the server's `detail` text, then the data is refetched.
- There is deliberately no reply, send or draft approval control.

## Backend and bot changes

- `sync_projects` (startup and `/sync-projects`) writes each non-archived project's thread id to its `discord_channel_id`, so "Work now" works for projects never prompted or whose thread was recreated.
- Work channel resolution now uses the project thread (order in `features/discord-tickets.md`).
- Ticket responses serialise datetimes as UTC with a `Z` suffix.

## Known limitations

- Grouping happens in the browser over the full ticket list; no pagination or search.
- No editing of title/body, deleting, or moving tickets between projects.
- The Schedule button's past-time check updates only on re-render; the server rejects past times with 422.
- An action error stays visible when the panel is reopened, until the next action.
- The refresh banner says "Refresh failed" even if only the orders or projects request failed.

## Files

- `dashboard/frontend/src/pages/Tickets.tsx`, `pages/ProjectDetail.tsx`
- `dashboard/frontend/src/components/tickets/`
- `dashboard/frontend/src/lib/tickets.ts` (tests: `tickets.test.ts`), `pacific.ts`, `api.ts`, `types.ts`
- `dashboard/backend/app/tickets.py`, `routers/tickets.py`
- `core/project_manager.py`
