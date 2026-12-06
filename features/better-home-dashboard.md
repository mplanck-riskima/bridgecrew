# better-home-dashboard

The dashboard home now shows what needs the owner, then recent ticket activity, then upcoming orders. Costs and the project roster stay on their own pages.

## The page
- **Waiting on you / Needs action:** tickets waiting on the owner, reply drafts awaiting approval (approve in Discord), uncertain or stuck replies, WhatsApp tickets never sent to an agent, and failed, missed or skipped orders.
- **Waiting on you / Backlog:** every backlog ticket.
- **Recent ticket activity:** last 7 days, grouped by project and feature.
- **Upcoming orders:** next run per order, from the scheduler (`next_run_at` on `GET /api/orders`).

The rules live in `dashboard/frontend/src/lib/home.ts`.

## Ticket features
Tickets have an optional `feature_name`: set by `/create-ticket` from the thread, by the new-ticket form or ticket panel, or by an agent (`update_ticket(feature_name=...)`). Working a ticket runs the order under that feature.

Orders (of any kind) now ignore a named feature that is completed or held by an agent thread, and run on the thread's current session instead.

## Deploy
Restart the bot after the dashboard is deployed.

Design: `docs/superpowers/specs/2026-12-06-better-home-dashboard-design.md`
