# cron-orders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add MCP tools to create/list/delete scheduled orders; rename "schedules" → "orders" throughout; add `feature_name` targeting and self-cancellation support.

**Architecture:** A new stdio MCP server (`orders_mcp_server.py`) wraps the dashboard REST API. The existing `/api/schedules` endpoints and frontend page are renamed to `/api/orders`. Two new prompt markers (`[order-id:{id}]`, `[order-feature:{name}]`) let the bot surface the order ID to Claude and route orders to a specific feature session. Claude can self-cancel by calling `delete_order(order_id)`.

**Tech Stack:** Python + `mcp` (FastMCP stdio), FastAPI, React/TypeScript, MongoDB (collection name `scheduled_tasks` unchanged)

**Spec:** This plan is self-contained; design decisions captured in the brainstorming conversation.

## Global Constraints

- MongoDB collection name `scheduled_tasks` must NOT be renamed (no migration required)
- Python accessor `scheduled_tasks_col()` → `orders_col()` in `db.py`
- API route: `/api/schedules` → `/api/orders` (no backward-compatibility alias needed)
- Frontend route: `/schedules` → `/orders`
- Marker: `[scheduled-order]` → `[order]` in all bot code
- `mcp>=1.0` added to bot's `requirements.txt` and installed in `venv`
- `orders_mcp_server.py` lives at project root, reads `.env` via `python-dotenv`
- `.mcp.json` entry uses `M:/bridgecrew/venv/Scripts/python.exe` as command

## Review Focus

- `delete_order` called with a stale/invalid ID should return a 404 from the API and the MCP tool should surface a clear error rather than silently succeed.
- `[order-feature:{name}]` with a name that has no active session on that project: bot should fall back to the project's default session, not crash.
- `create_order` without `discord_channel_id` and without a project `discord_channel_id` on file: `_run_task` falls back to `settings.DISCORD_CHANNEL_ID`; the MCP tool should document this.
- Renaming the frontend route to `/orders` without a redirect from `/schedules` will break any bookmarked link; accepted tradeoff (no external links expected).
- Orders firing with `[order-feature:{name}]` skip the FeatureGate UI — the `is_scheduled` flag already bypasses the gate, but the feature lookup must succeed silently if the feature name is wrong.

---

### Task 1: Rename backend — schedules → orders, add feature_name + new markers

**Files:**
- Modify: `dashboard/backend/app/db.py`
- Rename + modify: `dashboard/backend/app/routers/schedules.py` → `dashboard/backend/app/routers/orders.py`
- Modify: `dashboard/backend/app/scheduler.py`
- Modify: `dashboard/backend/app/main.py`

**Interfaces:**
- Produces: `GET/POST /api/orders`, `PUT /api/orders/{id}`, `DELETE /api/orders/{id}`, `POST /api/orders/{id}/trigger`
- Produces: `orders_col()` in `db.py` (keeps collection `"scheduled_tasks"`)
- Produces: `_run_task(task)` appends `[order]`, `[order-id:{_id}]`, `[order-feature:{feature_name}]` markers

- [ ] **Step 1: Rename `scheduled_tasks_col()` → `orders_col()` in `db.py`**

  In `get_db()["scheduled_tasks"]` keep the collection name. Rename only the Python function name. Update the return type comment.

- [ ] **Step 2: Create `dashboard/backend/app/routers/orders.py` from `schedules.py`**

  - Rename models `ScheduleCreate` → `OrderCreate`, `ScheduleUpdate` → `OrderUpdate`
  - Add `feature_name: str = ""` to both
  - Change all `scheduled_tasks_col()` calls → `orders_col()`
  - Change all route paths: `"/schedules"` → `"/orders"`, `"/schedules/{schedule_id}"` → `"/orders/{order_id}"`, `router.tags = ["orders"]`
  - In `_run_task()`: change `[scheduled-order]` → `[order]`; append `\n[order-id:{str(task["_id"])}]` to `full_prompt`; if `task.get("feature_name")`: append `\n[order-feature:{task["feature_name"]}]`
  - Delete `dashboard/backend/app/routers/schedules.py`

- [ ] **Step 3: Update `scheduler.py` imports**

  `from app.routers.schedules import _run_task` → `from app.routers.orders import _run_task`
  `from app.db import scheduled_tasks_col` → `from app.db import orders_col`
  Replace `scheduled_tasks_col()` with `orders_col()` (2 occurrences)

- [ ] **Step 4: Update `main.py`**

  `from app.routers import ... schedules` → `... orders`
  `app.include_router(schedules.router ...)` → `app.include_router(orders.router ...)`

- [ ] **Step 5: Verify backend starts**

  ```bash
  cd dashboard/backend && python -c "from app.main import app; print('OK')"
  ```
  Expected: `OK` with no import errors

- [ ] **Step 6: Commit**

  ```bash
  git add dashboard/backend/app/db.py dashboard/backend/app/routers/orders.py dashboard/backend/app/scheduler.py dashboard/backend/app/main.py
  git rm dashboard/backend/app/routers/schedules.py
  git commit -m "feat(orders): rename schedules→orders in backend, add feature_name + order markers"
  ```

---

### Task 2: Update bot — rename `[scheduled-order]` → `[order]`, parse new markers

**Files:**
- Modify: `discord_cogs/claude_prompt.py`
- Modify: `core/system_prompt.py`

**Interfaces:**
- Consumes: `[order]`, `[order-id:{id}]`, `[order-feature:{name}]` markers in dispatched prompts
- Produces: `is_scheduled` flag, `order_id` str, `order_feature_name` str extracted from prompt
- Produces: visible `Order ID: {id}` line appended to Claude's prompt when `order_id` present
- Produces: when `order_feature_name` set, feature resolved by name instead of default session

- [ ] **Step 1: Update marker detection in `on_message`**

  `discord_cogs/claude_prompt.py:414`:
  ```python
  is_scheduled_dispatch = is_self and "[order]" in message.content
  ```

- [ ] **Step 2: Update marker parsing in `_process_prompt`**

  At the `is_scheduled` detection block (~line 1569), change:
  - Detection: `r"\[scheduled-order\]"` → `r"\[order\]"`
  - Add after existing `scheduled_project_id` parse:
    ```python
    order_id = ""
    order_feature_name = ""
    order_id_match = _re.search(r"\[order-id:([^\]]+)\]", prompt, _re.IGNORECASE)
    if order_id_match:
        order_id = order_id_match.group(1).strip()
    order_feature_match = _re.search(r"\[order-feature:([^\]]+)\]", prompt, _re.IGNORECASE)
    if order_feature_match:
        order_feature_name = order_feature_match.group(1).strip()
    ```
  - Add strip patterns:
    ```python
    prompt = _re.sub(r"\s*\[order\]\s*", "", prompt, flags=_re.IGNORECASE)
    prompt = _re.sub(r"\s*\[order-id:[^\]]*\]\s*", "", prompt, flags=_re.IGNORECASE)
    prompt = _re.sub(r"\s*\[order-feature:[^\]]*\]\s*", "", prompt, flags=_re.IGNORECASE)
    ```
  - Remove the old `[scheduled-order]` strip line

- [ ] **Step 3: Append Order ID to Claude's prompt when present**

  After stripping markers (still inside `if is_scheduled:`), if `order_id`:
  ```python
  prompt += f"\n\nOrder ID (for self-cancellation): {order_id}"
  ```

- [ ] **Step 4: Add feature-by-name resolution**

  In `_process_prompt`, after the project is resolved (after the `scheduled_project_id` lookup block, ~line 1604) and state is loaded, before the standard MCP feature lookup:
  ```python
  if is_scheduled and order_feature_name and project:
      from core.mcp_client import get_features as _get_feats_order
      _order_feats = await _get_feats_order(project_dir)
      _order_feat = next(
          (f for f in _order_feats if f.get("name") == order_feature_name), None
      )
      if _order_feat:
          feature = Feature.from_dict(order_feature_name, _order_feat)
          # Use the feature's most recent active session, or its stored session_id
          _active_sess = next(
              (s.get("session_id") for s in _order_feat.get("sessions", [])
               if s.get("status") == "active"),
              _order_feat.get("session_id"),
          )
          if _active_sess:
              default_session_id = _active_sess
  ```
  This block runs before the existing MCP session-feature lookup, overriding it when `order_feature_name` is set.

- [ ] **Step 5: Update `SCHEDULED_ORDER_INSTRUCTIONS` in `core/system_prompt.py`**

  Add to the existing instruction string:
  ```
  "If this prompt includes 'Order ID (for self-cancellation): <id>', you may call "
  "delete_order(order_id='<id>') to permanently cancel this recurring order after "
  "completing the task — do this only when the task prompt says to cancel after "
  "completion or when you determine the order's condition is fully met."
  ```

- [ ] **Step 6: Commit**

  ```bash
  git add discord_cogs/claude_prompt.py core/system_prompt.py
  git commit -m "feat(orders): rename [scheduled-order]→[order], parse order-id/order-feature markers"
  ```

---

### Task 3: Rename frontend — schedules → orders, add feature_name field

**Files:**
- Modify: `dashboard/frontend/src/lib/types.ts`
- Modify: `dashboard/frontend/src/lib/api.ts`
- Rename + modify: `dashboard/frontend/src/pages/Schedules.tsx` → `dashboard/frontend/src/pages/Orders.tsx`
- Modify: `dashboard/frontend/src/App.tsx`
- Modify: `dashboard/frontend/src/components/Layout.tsx`

**Interfaces:**
- Consumes: `GET/POST/PUT/DELETE /api/orders` from Task 1
- Produces: `Order` type, `api.getOrders/createOrder/updateOrder/deleteOrder/triggerOrder`
- Produces: `/orders` route with feature_name form field

- [ ] **Step 1: Update `types.ts`**

  Rename `ScheduledTask` → `Order`. Add `feature_name?: string` field.

- [ ] **Step 2: Update `api.ts`**

  - Import `Order` instead of `ScheduledTask`
  - Rename all schedule methods → order methods, update endpoints:
    - `getSchedules` → `getOrders` → `/orders`
    - `createSchedule` → `createOrder` → `/orders`
    - `updateSchedule` → `updateOrder` → `/orders/{id}`
    - `deleteSchedule` → `deleteOrder` → `/orders/{id}`
    - `triggerSchedule` → `triggerOrder` → `/orders/{id}/trigger`
  - Fix type: `Omit<Order, "id" | "last_run" | "last_status">` for `createOrder`

- [ ] **Step 3: Create `Orders.tsx` from `Schedules.tsx`**

  - Rename component function `Schedules` → `Orders`
  - Replace all `ScheduledTask` → `Order`
  - Replace all `api.getSchedules/createSchedule/etc.` → `api.getOrders/createOrder/etc.`
  - Add `feature_name: ""` to the form state
  - Add a `feature_name` input in the form grid (label `Feature Name (optional)`, placeholder `e.g. Bugs & Fixes`)
  - Change form field setter: `onChange` for `feature_name`
  - In `save()`, include `feature_name` in the form payload (already included via spread)
  - Change `startEdit()` to include `feature_name: s.feature_name ?? ""`
  - Change `cancelForm()` to include `feature_name: ""`
  - In the card body, add a `FEATURE` row displaying `s.feature_name || "—"`
  - Update "Edit Scheduled Task" / "New Scheduled Task" text → "Edit Order" / "New Order"
  - Update "NO SCHEDULED TASKS ON RECORD" → "NO ORDERS ON RECORD"
  - Delete `Schedules.tsx`

- [ ] **Step 4: Update `App.tsx`**

  `import Schedules from "./pages/Schedules"` → `import Orders from "./pages/Orders"`
  `<Route path="schedules" element={<Schedules />} />` → `<Route path="orders" element={<Orders />} />`

- [ ] **Step 5: Update `Layout.tsx` nav item**

  `{ to: "/schedules", label: "ORDERS", sub: "Schedules" }` → `{ to: "/orders", label: "ORDERS", sub: "Orders" }`

- [ ] **Step 6: Verify frontend builds**

  ```bash
  cd dashboard/frontend && npm run build 2>&1 | tail -20
  ```
  Expected: build succeeds with no TypeScript errors

- [ ] **Step 7: Commit**

  ```bash
  git add dashboard/frontend/src/lib/types.ts dashboard/frontend/src/lib/api.ts
  git add dashboard/frontend/src/pages/Orders.tsx dashboard/frontend/src/App.tsx dashboard/frontend/src/components/Layout.tsx
  git rm dashboard/frontend/src/pages/Schedules.tsx
  git commit -m "feat(orders): rename frontend schedules→orders, add feature_name field"
  ```

---

### Task 4: New `orders_mcp_server.py` + register in `.mcp.json`

**Files:**
- Create: `orders_mcp_server.py`
- Modify: `requirements.txt`
- Modify: `C:/Users/mplanck/.claude/.mcp.json`

**Interfaces:**
- Consumes: `BRIDGECREW_API_URL`, `BRIDGECREW_API_KEY` env vars (or `.env` file)
- Consumes: `/api/orders`, `/api/projects`, `/api/prompts` from dashboard
- Produces: MCP tools `list_orders`, `create_order`, `delete_order`, `list_projects`, `list_personas` over stdio

- [ ] **Step 1: Add `mcp>=1.0` to `requirements.txt`**

  Append `mcp>=1.0` to `M:/bridgecrew/requirements.txt`.

- [ ] **Step 2: Install `mcp` in the venv**

  ```bash
  M:/bridgecrew/venv/Scripts/pip install "mcp>=1.0"
  ```

- [ ] **Step 3: Create `orders_mcp_server.py`**

  Structure:
  ```python
  #!/usr/bin/env python3
  """Stdio MCP server for managing BridgeCrew scheduled orders."""
  from __future__ import annotations
  import os
  from pathlib import Path
  from typing import Any
  import httpx
  from dotenv import load_dotenv
  from mcp.server.fastmcp import FastMCP

  _env = Path(__file__).parent / ".env"
  if _env.exists():
      load_dotenv(_env)

  _API_URL = os.environ.get("BRIDGECREW_API_URL", "").rstrip("/")
  _API_KEY  = os.environ.get("BRIDGECREW_API_KEY", "")

  def _api(method: str, path: str, **kwargs) -> Any:
      """Synchronous HTTP call to dashboard API. Raises on HTTP error."""
      with httpx.Client(timeout=10) as c:
          resp = getattr(c, method)(
              f"{_API_URL}{path}",
              headers={"Authorization": f"Bearer {_API_KEY}", "Content-Type": "application/json"},
              **kwargs,
          )
          resp.raise_for_status()
          return None if resp.status_code == 204 else resp.json()

  mcp = FastMCP("orders-mcp")

  @mcp.tool()
  def list_orders() -> list[dict]:
      """Return all scheduled orders."""
      return _api("get", "/api/orders") or []

  @mcp.tool()
  def create_order(
      name: str,
      prompt: str,
      cron_expr: str,
      project_id: str = "",
      discord_channel_id: str = "",
      prompt_template_id: str = "",
      feature_name: str = "",
      enabled: bool = True,
  ) -> dict:
      """Create a new scheduled order.
      Call list_projects() and list_personas() first to look up IDs.
      cron_expr must be a 5-field cron expression (minute hour day month weekday).
      If discord_channel_id is omitted, the order fires on the bot's default channel."""
      return _api("post", "/api/orders", json={
          "name": name, "prompt": prompt, "cron_expr": cron_expr,
          "project_id": project_id, "discord_channel_id": discord_channel_id,
          "prompt_template_id": prompt_template_id,
          "feature_name": feature_name, "enabled": enabled,
      })

  @mcp.tool()
  def delete_order(order_id: str) -> dict:
      """Delete a scheduled order by its ID.
      Call this from within a running order to self-cancel it."""
      _api("delete", f"/api/orders/{order_id}")
      return {"deleted": True, "order_id": order_id}

  @mcp.tool()
  def list_projects() -> list[dict]:
      """Return all projects with project_id, name, and discord_channel_id."""
      projects = _api("get", "/api/projects") or []
      return [
          {"project_id": p["project_id"], "name": p["name"],
           "discord_channel_id": p.get("discord_channel_id", "")}
          for p in projects
      ]

  @mcp.tool()
  def list_personas() -> list[dict]:
      """Return all prompt templates (personas) with id and name."""
      templates = _api("get", "/api/prompts") or []
      return [{"id": t["id"], "name": t["name"]} for t in templates]

  if __name__ == "__main__":
      mcp.run()  # stdio transport
  ```

- [ ] **Step 4: Smoke-test the server starts**

  ```bash
  echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"0"}}}' | M:/bridgecrew/venv/Scripts/python.exe M:/bridgecrew/orders_mcp_server.py
  ```
  Expected: JSON response with `"result"` containing server info (may time out waiting for more input — that's fine; just check the first line is valid JSON).

- [ ] **Step 5: Register in `~/.claude/.mcp.json`**

  Add entry to `C:/Users/mplanck/.claude/.mcp.json`:
  ```json
  "orders-mcp": {
    "type": "stdio",
    "command": "M:/bridgecrew/venv/Scripts/python.exe",
    "args": ["M:/bridgecrew/orders_mcp_server.py"]
  }
  ```

- [ ] **Step 6: Commit**

  ```bash
  git add orders_mcp_server.py requirements.txt
  git commit -m "feat(orders): add orders_mcp_server.py with list/create/delete/list_projects/list_personas tools"
  ```

---

### Task 5: Update CLAUDE.md + feature doc, then push

**Files:**
- Modify: `CLAUDE.md`
- Create: `features/cron-orders.md`

- [ ] **Step 1: Update CLAUDE.md features section**

  Add `cron-orders` bullet to the `## Features` section:
  ```
  - **cron-orders**: MCP tools (`list_orders`, `create_order`, `delete_order`, `list_projects`, `list_personas`) to manage scheduled orders from any Claude session; orders renamed throughout from "schedules"; orders support `feature_name` targeting and self-cancellation via `delete_order`. See `features/cron-orders.md`.
  ```
  Update the existing `orders-improvements` bullet if it references "schedules" routes.

- [ ] **Step 2: Create `features/cron-orders.md`**

  Document: what orders are, the MCP tools and their signatures, the `feature_name` field, self-cancellation via `delete_order`, the rename from schedules, the `[order]`/`[order-id]`/`[order-feature]` markers.

- [ ] **Step 3: Final verification**

  ```bash
  cd M:/bridgecrew && python -c "import orders_mcp_server; print('server imports OK')"
  cd dashboard/backend && python -c "from app.routers.orders import router; print('orders router OK')"
  ```

- [ ] **Step 4: Commit + push**

  ```bash
  git add CLAUDE.md features/cron-orders.md
  git commit -m "docs: add cron-orders feature doc and update CLAUDE.md"
  git push
  ```
