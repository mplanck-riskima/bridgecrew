import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useLocation } from "react-router";
import OrderGroups from "@/components/orders/OrderGroups";
import { inputCls, primaryBtn } from "@/components/tickets/shared";
import { api } from "@/lib/api";
import { listOrders } from "@/lib/orders";
import type { StatusView } from "@/lib/orders";
import { errorDetail } from "@/lib/tickets";

const VIEWS: { value: StatusView; label: string }[] = [
  { value: "active", label: "Active" },
  { value: "paused", label: "Paused" },
  { value: "finished", label: "Finished" },
  { value: "all", label: "All" },
];

/** One project's orders, for the project page. */
export default function ProjectOrders({ projectId }: { projectId: string }) {
  const { pathname } = useLocation();
  const [status, setStatus] = useState<StatusView>("active");
  const ordersQuery = useQuery({ queryKey: ["orders"], queryFn: api.getOrders, refetchInterval: 30_000 });

  // Order pages return to the project page on this tab.
  const back = `${pathname}?tab=orders`;
  const orders = ordersQuery.data;
  const mine = orders?.filter((o) => o.project_id === projectId) ?? [];
  const { attention, rows } = listOrders(mine, { status, project: "", q: "" });

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <select
          aria-label="Status filter"
          className={`${inputCls} max-w-[10rem]`}
          value={status}
          onChange={(e) => setStatus(e.target.value as StatusView)}
        >
          {VIEWS.map((v) => (
            <option key={v.value} value={v.value}>{v.label}</option>
          ))}
        </select>
        <Link to={`/orders/new?project=${encodeURIComponent(projectId)}`} state={{ back }} className={primaryBtn}>
          + New Order
        </Link>
      </div>

      {ordersQuery.error && (
        <div role="alert" className="border border-lcars-red text-lcars-red font-mono text-sm p-2 break-words">
          {orders ? "Refresh failed, showing last data: " : ""}
          {errorDetail(ordersQuery.error)}
        </div>
      )}

      {!orders ? (
        !ordersQuery.error && <div className="text-lcars-muted font-mono text-sm animate-pulse p-4">── RETRIEVING ──</div>
      ) : mine.length === 0 ? (
        <div className="text-lcars-muted font-mono text-sm p-4">NO ORDERS FOR THIS PROJECT</div>
      ) : attention.length === 0 && rows.length === 0 ? (
        <div className="text-lcars-muted font-mono text-sm p-4">No orders match</div>
      ) : (
        <OrderGroups attention={attention} rows={rows} projectName={() => ""} back={back} showProject={false} />
      )}
    </div>
  );
}
