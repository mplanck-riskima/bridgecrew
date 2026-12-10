# Retire project maintainers (design)

## Why

A maintainer is a recurring order with a fixed prompt: three text fields (log sources, detection, fix)
pasted into one prompt and posted to the project's Discord thread. Orders now do the same job and have
a much better view. Two systems to keep working is one too many, and the maintainer path looks stale
(its prompt ends in `[scheduled-order]`, which the bot does not recognise as the `[order]` marker).

## Goals

- Every existing maintainer keeps running, as a recurring order, with no duplicate runs.
- Afterwards, all maintainer code is gone.

## Non-goals / anti-goals

- No automatic migration at startup, and nothing is run against the real database by me.
- The old `project_maintainers` collection is never dropped; it stays as a backup.
- No per-order activity retention (`log_ttl_days`). Orders use the normal 7-day retention. (Owner did not
  answer; this was the proposed default.)

## Approaches

- **A. Two stages (chosen):** ship the migration and the new tab with the old code still in place, owner
  runs the script and checks, then delete the maintainer code. No gap in runs; two merges.
- B. Migrate at backend startup, delete in one go: no manual step, but startup writes to production and a
  half-finished run could leave neither maintainers nor orders.
- C. Script and deletion together: one merge, but maintainers stop running between deploy and script.

## Stage 1: migrate (maintainer code stays)

**Script** `dashboard/backend/migrate_maintainers_to_orders.py`, in the style of `migrate_feature_ids.py`
(`MONGODB_URI`, optional `MONGODB_DATABASE`, `--dry-run`).

- For each document in `project_maintainers`, create one order with:
  - `name` = maintainer name; `project_id` unchanged; `cron_expr`, `enabled`, `last_run`, `last_status` copied.
  - `prompt` = the text `_build_prompt` produces today, without the trailing `[scheduled-order]...` marker.
  - `discord_channel_id` = the project's `discord_channel_id` (an empty order channel would post to the
    main channel, unlike maintainers). If the project is missing or has none, the maintainer is skipped
    and reported.
  - all other order fields as the Orders API creates them; `migrated_from_maintainer` = maintainer id.
- Then set the maintainer's `enabled` to false so it cannot also fire. Maintainer documents are otherwise untouched.
- Idempotent: a maintainer whose id already appears in `migrated_from_maintainer` is skipped.
- Prints one line per maintainer (created / skipped and why) and a total. `--dry-run` writes nothing.
- The backend must reload to pick the new orders up: restart it. Until then neither version runs.

**Project page:** the MAINTAINER tab is replaced by an **ORDERS** tab: that project's orders as rows
(reusing the Orders list rows) linking to `/orders/:id`, plus a "+ New Order" link that opens `/orders/new`
with the project preselected. (Needs a `?project=` preset on the order page and the row component shared.)

**Owner then:** runs the script (dry-run first), restarts the backend, checks the new orders in the Orders
view. Stage 2 starts only on their go-ahead.

## Stage 2: delete

Remove, with tests and docs that refer to them:

- Backend: `routers/maintainers.py`, its router line in `main.py`, `project_maintainers_col` in `db.py`,
  the maintainer job loop and `_fire_maintainer` in `scheduler.py`, `ttl_days` and `expires_at` handling in
  `routers/activity.py`, the `expires_at` index creation in `db.py` (an index already in Mongo is harmless).
- Bot: `[maintainer-run:N]` parsing and the `ttl_days` argument in `discord_cogs/claude_prompt.py`;
  `ttl_days` in `core/bridgecrew_client.py`.
- Frontend: `MaintainerTab.tsx`, maintainer calls in `api.ts`, `ProjectMaintainer` in `types.ts`, maintainer
  state in `ProjectDetail.tsx`.
- Tests: `test_maintainers.py`, `test_maintainer_scheduler.py` (two of today's failing tests), maintainer
  references in other tests. The migration script is deleted too (one-off; stays in git history).
- Docs: mark `features/project-maintainers.md` as retired; mention in the feature entry.

## Constraints

- Work in a worktree. Other sessions are editing `main`, including `orders.py`.
- Tests must not touch a real database or Discord.

## Left to the builder

- Exact order document shape: copy from `create_order` in `routers/orders.py`.
- How the `?project=` preset and row sharing are done in the frontend.
- Whether any maintainer references remain in `orders_mcp_server.py` or scripts (a search found none).
