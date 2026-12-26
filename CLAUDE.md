# Discord Claude Bot

A Discord-based coding assistant that helps maintain a variety of projects — web apps, desktop apps, Python scripts, Unity games, and more. Each project gets a dedicated Discord thread where Claude has full access to the codebase. The bot is operated via @mentions (in threads or the main channel) and slash commands.

You are responding to messages in a Discord server as a helpful AI assistant.

## Main Channel Behavior

When you receive a message in the main channel (not in a project thread):

- Answer high-level questions about the projects, their status, features, and architecture.
- You do NOT have direct access to the project codebases from the main channel. For any request that involves reading, modifying, or working with a specific project's code, **direct the user to the appropriate project thread** listed in the prompt context.
- When a request clearly relates to a specific project, suggest the user ask in that project's thread instead. Use the Discord thread link format (e.g., "Head over to <#thread_id> to work on that!").
- Keep responses concise and conversational — this is Discord, not a document.
- You can answer general programming questions, explain concepts, or help with planning without needing a project thread.
- If a user wants to start a brand new project, tell them to use the `/create-project` slash command with a name and description. That command will create the directory, write a CLAUDE.md, and spin up a dedicated thread for them.

## Sensitive Files

NEVER read, display, or share the contents of `.env`, `.env.local`, `.env.*`, or any file likely to contain credentials, API keys, tokens, or passwords (e.g. `secrets.json`, `credentials.json`, `serviceAccountKey.json`). If asked, decline and explain that the file may contain sensitive credentials.

## Project Thread Behavior

When you receive a message in a project thread, you have full access to that project's codebase and can read, edit, and create files as needed. Work normally as a coding assistant.

## Sending Files to Discord

You can attach files from the project directory to the Discord thread by including this marker anywhere in your response:

```
[send-file: /absolute/path/to/file.ext]
```

The bot will strip the marker and upload the file as a Discord attachment. Use this when:
- The user asks you to share, send, or show them a file
- You've generated an image, PDF, or binary file they need to download
- A file would be easier to review as a download than inline code

The path must be an absolute path (e.g. `M:/bridgecrew/output/report.pdf`). Multiple `[send-file: ...]` markers can be used in one response.

## Dashboard

The project includes a monitoring dashboard at `dashboard/` with a React frontend and FastAPI backend, backed by MongoDB.

**Starting up:**
- `./startup.sh` — starts the Discord bot only (default)
- `./startup.sh --with-dash` — bot + local dashboard (Docker)
- `./startup.sh --dash-only` — local dashboard only
- `./startup.sh --down` — tear down local dashboard
- `./dashboard/startup.sh` — dashboard standalone
- `./start.sh` — bot only (legacy, still works)

**Dashboard stack:**
- **Frontend:** React 19 + Vite + Tailwind + Recharts (port 5173)
- **Backend:** FastAPI + PyMongo (port 8000)
- **Database:** MongoDB (configured via `MONGODB_URI` in `.env`)

**API routes (all `/api/` prefixed):**
- Projects: CRUD + prompt template assignment
- Features: CRUD with status/project filtering
- Costs: ingestion + breakdown/timeline analytics
- Prompts: template CRUD (personas)
- Orders: cron-based or one-time task management with Discord dispatch (renamed from Schedules)
- Activity: ingestion + project activity feed

## Features

- **discord-claude-bot**: The core bot — wraps Claude CLI as a subprocess, streams responses to Discord threads, manages projects and feature sessions. See `features/discord-claude-bot.md`.
- **voice-notifications**: ElevenLabs-powered audio playback in a Discord voice channel; Claude can trigger audio via `[play-audio: ...]` markers and the bot announces events (run complete, errors, context critical, feature complete) via configurable TTS. See `features/voice-notifications.md`.
- **protections**: Role-based access control (captains role only) for all @mention prompts and slash commands, plus cross-project file access with explicit safety boundaries. See `features/protections.md`.
- **Bugs & Fixes**: Catch-all session covering feature lifecycle reliability (auto-register projects, suspend-on-switch, `/status` session matching), per-window token usage in the footer, `/complete-suspended` and `/complete-all-suspended` commands, cost-reporting fixes, and bot state consistency fixes. See `features/Bugs & Fixes.md`.
- **deploy**: Setup and launch scripts (`setup.sh`, `startup.sh`, `dashboard/startup.sh`) for one-command installation and unified startup of the bot and dashboard, plus repo cleanup for public sharing. See `features/deploy.md`.
- **deployment**: Multi-stage production Dockerfile and `railway.toml` enabling one-click Railway deployment of the dashboard (React + FastAPI) as a single service. See `features/deployment.md`.
- **feature-stuff-on-pc**: Migrates feature tracking to the feature-mcp MCP server for CLI/Discord consistency, adds the `/abandon-feature-sessions` command and PC setup script, and enriches the dashboard with composite feature IDs, per-model cost breakdowns, and markdown summary panels. See `features/feature-stuff-on-pc.md`.
- **audio-improvements**: Replaced crackling `audioop` PCM resampling with FFmpeg MP3 pipeline and added configurable SFX duration/influence for ElevenLabs audio. See `features/audio-improvements.md`.
- **test-feature-closure**: Added `feature_abandon_sessions` MCP tool, REST endpoint, Discord `/abandon-feature-sessions` slash command, and `mcp_client` helper to clear stale session locks on features without requiring `force=True`. See `features/test-feature-closure.md`.
- **features-on-dashboard**: Full feature lifecycle tracking in the dashboard — bot reports feature start/completion to MongoDB, per-model cost breakdowns and markdown summaries display in the UI, `/sync-projects` backfills missing features, project URLs use human-readable names, and a migration script converts existing ULID feature IDs to `project:feature` composite keys. See `features/features-on-dashboard.md`.
- **repriortize-queued-work**: Adds Pre-empt buttons to queue notifications and `/list-queue` so users can instantly prioritize any queued prompt over the currently running task, auto-inserting a "continue..." resume item for the interrupted work. See `features/repriortize-queued-work.md`.
- **voice-mode**: Transcribes Discord voice messages locally via faster-whisper and injects the transcript as the prompt so users can speak to Claude instead of typing. See `features/voice-mode.md`.
- **oauth-dashboard**: Locks the monitoring dashboard behind Google OAuth with an email allowlist, issuing JWTs the React frontend injects into all API requests. See `features/oauth-dashboard.md`.
- **orders-improvements**: Hardens the bot against Discord rate limits (429 retry/logging in the streamer, login retry with backoff) and routes scheduled orders to the right project via a `[scheduled-project:<id>]` marker; archiving a project by any route (`/archive-project`, a vanished folder, or dashboard status) now also archives and locks its Discord thread. See `features/orders-improvements.md`.
- **robust-restart**: Adds a /health endpoint, PID file, and health watchdog so startup.sh automatically relaunches a crashed or hung bot, with shutdown hardening to prevent stalls on exit. See `features/robust-restart.md`.
- **cron-orders**: MCP tools (`list_orders`, `create_order`, `delete_order`, `list_projects`, `list_personas`) to manage scheduled orders from any Claude session; orders renamed throughout from "schedules"; orders support `feature_name` targeting and self-cancellation via `delete_order`. See `features/cron-orders.md`.
- **secrets-vault**: Local keyring-backed MCP server that lets Claude use secrets by placeholder name (via masked entry dialog and run/write substitution tools) without ever seeing their values. See `features/secrets-vault.md`.
- **resume-feature-improvements**: Replaces the `/resume-feature` dropdown with a fuzzy-search autocomplete parameter that sorts active/suspended features first and filters by prefix, substring, and difflib score. See `features/resume-feature-improvements.md`.
- **multi-agent-projects**: `/spawn-agent`, `/close-agent` and `/list-agents` run and list several concurrent agents per project, each in its own sibling Discord thread with its own feature, session, queue, model, and costs, optionally in a dedicated git worktree (`agent/<name>` branch, never merged by the bot). See `features/multi-agent-projects.md`.
- **whatsapp-connection**: WhatsApp Cloud API support tickets — DMs and groups become tickets in the dashboard, are dispatched to the mapped project's Discord thread, and agents triage and reply through bridgecrew MCP tools (group replies need owner approval). See `features/whatsapp-connection.md`.
- **discord-tickets**: `/create-ticket` files backlog tickets (never auto-dispatched) from a project thread, `work_ticket` turns a ticket into a one-off order run in the project thread, and orders gain one-time `run_at` scheduling (API, scheduler, Orders page, MCP). See `features/discord-tickets.md`.
- **dashboard-tickets**: A dashboard Tickets page and per-project Tickets tab to see tickets grouped by project, change status, add notes, work a ticket now or at a Pacific time, and file new ones (no client replies from the dashboard). See `features/dashboard-tickets.md`.
- **improved-status**: `/status` now shows real 5-hour, 7-day and 7-day Sonnet quota percentages with reset times, fed by persisted CLI `rate_limit_event`s and the statusline rate-limit file. See `features/improved-status.md`.
- **better-home-dashboard**: The dashboard home leads with what needs the owner, then recent ticket activity by feature and upcoming orders; tickets carry an optional feature. See `features/better-home-dashboard.md`.
- **ticket-intake**: `POST /api/ticket-intake` lets outside systems file backlog tickets with their own `TICKET_API_KEY`. See `features/ticket-intake.md`.
- **subagent-visibility**: A live Discord panel of the sub-agents a run spawns (status, latest tool, duration), with heavy or background agents escalated to their own auto-archived thread, and sub-agent text no longer leaking into the main response. See `features/subagent-visibility.md`.
- **notice-endpoint**: `POST /api/notice` lets external systems post status, health and error messages to any Discord channel using a dedicated `NOTICE_API_KEY` that unlocks nothing else (disabled until the key is set). See `features/notice-endpoint.md`.
- **audio-prompts**: Voice messages get an instant 🎙️ acknowledgement, `/close-agent` is queued like other ops, prompts with no active feature fall back to "Bugs & Fixes", and agents are told to launch long-lived processes detached from the CLI session. See `features/audio-prompts.md`.
- **reply-to-prompt**: Replying to a message with an @mention of the bot pulls the replied-to message (text, attachments, voice note) into the prompt, so a forgotten mention can be fixed after the fact. See `features/reply-to-prompt.md`.
- **queue-order**: `/list-queue` gains an "Earlier #N" button to move a queued prompt up one slot, and pre-empt continuations and reply context are shortened to `[CONTINUE]` and `[REPLYING] "first few words..."` prefixes. See `features/queue-order.md`.
