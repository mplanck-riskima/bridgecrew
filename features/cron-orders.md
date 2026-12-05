# cron-orders

**Started:** 2026-11-22  
**Completed:** 2026-11-22  
**Cost:** $1.4438

## Summary

Added MCP tools (list_orders, create_order, delete_order, list_projects, list_personas) via new orders_mcp_server.py (stdio FastMCP). Renamed "schedules" → "orders" throughout: backend routes /api/orders, frontend /orders page, Order type. Added feature_name field for session targeting. Added [order-id:{id}] self-cancellation mechanism. Updated bot to parse new markers, bypass feature gate for scheduled orders, and append Order ID to Claude's visible prompt.
