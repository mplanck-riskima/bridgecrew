# ticket-intake

`POST /api/ticket-intake` lets outside systems file tickets.

Set `TICKET_API_KEY` on the dashboard to turn it on (unset: 503). The key does nothing else. Limit: 30 requests a minute.

```bash
curl -X POST "$DASHBOARD_URL/api/ticket-intake" \
  -H "Authorization: Bearer $TICKET_API_KEY" -H "Content-Type: application/json" \
  -d '{"project":"mappa","title":"Disk nearly full","source":"monitor","external_ref":"disk-1","description":"90% used"}'
```

Required: `project` (name or id), `title`, `source`. Optional: `description`, `external_ref`, `feature_name`.

- Tickets are always backlog. They are never sent to an agent until you work them.
- Same `source` + `external_ref` on an unfinished ticket adds a "repeat" entry instead of a new ticket.
- Response: `{"id": "...", "created": true}` (201), or `created: false` (200) for a repeat.
