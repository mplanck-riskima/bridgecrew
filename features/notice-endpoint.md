# notice-endpoint

`POST /api/notice` on the dashboard backend lets any external process post a message to any Discord channel, authenticated with a dedicated `NOTICE_API_KEY`.

## Why
External systems (e.g. the mom school site) need to send status updates, health check-ins and errors (like a Momence timeout) into a Discord thread. The shared `BRIDGECREW_API_KEY` unlocks every dashboard route, so a separate notice-only key limits the blast radius of a leak.

## Design
- Route: `POST /api/notice`, outside the `require_auth` group. Own dependency checks `Authorization: Bearer <NOTICE_API_KEY>` with `hmac.compare_digest`. The shared key and JWTs are NOT accepted; the notice key does not unlock other routes.
- `NOTICE_API_KEY` unset -> endpoint returns 503 (disabled).
- Body: `{"channel_id": "<digits>", "message": "...", "level": "info|warn|error", "source": "optional-label"}`.
- Posted as `🔴 **[source]** message` (ℹ️ info, ⚠️ warn, 🔴 error). No @mention, `allowed_mentions: {parse: []}`, so it never triggers Claude or pings anyone. Truncated to 2000 chars.
- In-memory rate limit: 30 requests / 60s (single instance).
- Responses: `{"status":"sent"}`; 401 bad key; 422 bad body; 429 rate limited; 502 Discord error; 503 unconfigured.

## Usage
```
curl -X POST https://<dashboard-host>/api/notice \
  -H "Authorization: Bearer $NOTICE_API_KEY" -H "Content-Type: application/json" \
  -d '{"channel_id":"1489342868337463386","message":"Momence timed out","level":"error","source":"mom-school"}'
```

## Files
- `dashboard/backend/app/routers/notice.py`
- `dashboard/backend/tests/test_notice.py`
- `NOTICE_API_KEY` in `config.py` and `.env.example`
