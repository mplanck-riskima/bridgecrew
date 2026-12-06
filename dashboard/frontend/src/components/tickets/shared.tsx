/** Styling and small pieces shared by the ticket components. */

import { formatPacific } from "@/lib/pacific";
import type { Order, Ticket } from "@/lib/types";

export const inputCls =
  "w-full bg-lcars-panel border border-lcars-border text-lcars-text font-mono text-sm px-3 py-2 focus:outline-none focus:border-lcars-orange placeholder:text-lcars-muted";
export const labelCls = "block text-xs font-mono tracking-widest text-lcars-muted uppercase mb-1";
export const primaryBtn =
  "px-4 py-1.5 text-xs font-mono font-bold tracking-widest uppercase bg-lcars-orange text-black hover:bg-lcars-amber disabled:opacity-40 transition-colors";
export const secondaryBtn =
  "px-4 py-1.5 text-xs font-mono font-bold tracking-widest uppercase border border-lcars-border text-lcars-muted hover:text-lcars-text hover:border-lcars-muted disabled:opacity-40 transition-colors";

/** The ticket's linked work order: name, last status and scheduled time. */
export function LinkedOrder({ ticket, orders }: { ticket: Ticket; orders: Order[] }) {
  if (!ticket.related_order_id) return <span className="text-lcars-muted">No order</span>;
  const order = orders.find((o) => o.id === ticket.related_order_id);
  if (!order) return <span className="text-lcars-muted">Order {ticket.related_order_id}</span>;
  return (
    <span className="text-lcars-amber break-words">
      {order.name} · {order.last_status}
      {order.run_at ? ` · ${formatPacific(order.run_at)}` : ""}
    </span>
  );
}
