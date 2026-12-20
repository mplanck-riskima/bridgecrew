# better-home-dashboard

**Started:** 2026-12-06  
**Completed:** 2026-12-06  
**Cost:** $5.9132

## Summary

The dashboard home now leads with what is waiting on the owner (Needs action, then every backlog ticket), followed by recent ticket activity grouped by project and feature, and upcoming orders. Cost panels and the project roster were removed from the home page. Merged and pushed to main (d00425f); the Railway deploy was not verified.

Also delivered:
- Tickets have an optional feature_name (API, /create-ticket, UI picker, MCP tools); working a ticket runs under it. Orders ignore a named feature that is completed or held by an agent thread.
- GET /api/orders reports next_run_at from the scheduler.
- POST /api/ticket-intake lets outside systems file backlog tickets with their own TICKET_API_KEY; never auto-dispatched, repeats merged by source + external_ref, text flagged as untrusted.
- /model works in the main channel with its own saved model.
- Fixed cron weekdays firing a day late: they now follow standard cron (0 or 7 = Sunday) for orders and maintainers.

Key files: dashboard/frontend/src/lib/home.ts (inclusion and sorting rules), src/pages/Dashboard.tsx, src/components/home/, dashboard/backend/app/routers/ticket_intake.py, app/tickets.py, app/scheduler.py, discord_cogs/{claude_prompt,tickets,status}.py, orders_mcp_server.py. Design and plan are in docs/superpowers/.

Design decisions: tickets get a feature only when it is known (no auto-classification or backfill); the page is assembled in the browser from existing feeds; no reply or draft-approval controls in the dashboard; intake is backlog-only and its key cannot read anything.

Open items: set TICKET_API_KEY in Railway to enable intake; restart the bot after deploy; revisit any schedule that was adjusted to work around the weekday bug; 6 older backend auth/maintainer tests still fail.
