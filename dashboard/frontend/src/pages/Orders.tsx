import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useSearchParams } from "react-router";
import { inputCls, primaryBtn } from "@/components/tickets/shared";
import { api } from "@/lib/api";
import { isFinished, listOrders, resultLabel, scheduleLabel } from "@/lib/orders";
import type { StatusView } from "@/lib/orders";
import { formatPacific } from "@/lib/pacific";
import { errorDetail } from "@/lib/tickets";
import type { Order } from "@/lib/types";

const REFRESH_MS = 30_000;

const VIEWS: { value: StatusView; label: string }[] = [
  { value: "active", label: "Active" },
  { value: "paused", label: "Paused" },
  { value: "finished", label: "Finished" },
  { value: "all", label: "All" },
];

const RESULT_COLORS: Record<string, string> = {
  dispatched: "text-lcars-green",
  failed: "text-lcars-red",
  missed: "text-lcars-red",
  skipped: "text-lcars-amber",
  superseded: "text-lcars-amber",
};

const headingCls = "px-3 py-1 border-b border-lcars-border text-xs font-mono tracking-[0.2em] uppercase";

function Rows({ orders, projectName, from }: { orders: Order[]; projectName: (id: string) => string; from: string }) {
  return (
    <div className="divide-y divide-lcars-border">
      {orders.map((o) => {
        const when = isFinished(o) ? (o.completed_at ?? o.last_run ?? o.run_at) : o.enabled ? o.next_run_at : null;
        return (
          <Link
            key={o.id}
            to={`/orders/${o.id}`}
            state={{ from }}
            className="flex flex-col sm:grid sm:grid-cols-[13rem_minmax(0,2fr)_minmax(0,1fr)_minmax(0,1.5fr)_5rem] sm:items-center gap-x-3 gap-y-0.5 px-3 py-2 text-xs font-mono hover:bg-lcars-border/30 transition-colors"
          >
            <span className="text-lcars-amber">{when ? formatPacific(when) : "—"}</span>
            <span className="text-lcars-text text-sm break-words sm:truncate" title={o.name}>{o.name}</span>
            <span className="text-lcars-cyan truncate">{projectName(o.project_id)}</span>
            <span className="text-lcars-muted truncate" title={scheduleLabel(o)}>{scheduleLabel(o)}</span>
            <span className={RESULT_COLORS[o.last_status] ?? "text-lcars-muted"}>{resultLabel(o)}</span>
          </Link>
        );
      })}
    </div>
  );
}

export default function Orders() {
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const status = VIEWS.find((v) => v.value === params.get("status"))?.value ?? "active";
  const project = params.get("project") ?? "";
  const q = params.get("q") ?? "";

  const ordersQuery = useQuery({ queryKey: ["orders"], queryFn: api.getOrders, refetchInterval: REFRESH_MS });
  const projectsQuery = useQuery({ queryKey: ["allProjects"], queryFn: api.getAllProjects, refetchInterval: REFRESH_MS });

  /** Filters live in the URL so coming back from an order restores them. */
  const setFilter = (key: string, value: string) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value && !(key === "status" && value === "active")) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );

  const orders = ordersQuery.data;
  const projects = projectsQuery.data ?? [];
  const failure = ordersQuery.error ?? projectsQuery.error;
  const projectName = (id: string) => projects.find((p) => p.project_id === id)?.name ?? "—";
  const projectOptions = projects
    .filter((p) => p.project_id === project || orders?.some((o) => o.project_id === p.project_id))
    .sort((a, b) => a.name.localeCompare(b.name));
  const { attention, rows } = listOrders(orders ?? [], { status, project, q });

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="w-1 h-6 bg-lcars-orange" />
          <h1 className="text-lcars-orange font-mono text-xs tracking-[0.3em] uppercase">Standing Orders</h1>
        </div>
        <Link to="/orders/new" state={{ from: location.search }} className={primaryBtn}>+ New Order</Link>
      </div>

      <div className="flex flex-col sm:flex-row gap-2">
        <select
          aria-label="Status filter"
          className={`${inputCls} sm:max-w-[10rem]`}
          value={status}
          onChange={(e) => setFilter("status", e.target.value)}
        >
          {VIEWS.map((v) => (
            <option key={v.value} value={v.value}>{v.label}</option>
          ))}
        </select>
        <select
          aria-label="Project filter"
          className={`${inputCls} sm:max-w-[16rem]`}
          value={project}
          onChange={(e) => setFilter("project", e.target.value)}
        >
          <option value="">All projects</option>
          <option value="none">No project</option>
          {projectOptions.map((p) => (
            <option key={p.project_id} value={p.project_id}>{p.name}</option>
          ))}
        </select>
        <input
          type="search"
          aria-label="Search orders"
          placeholder="Search name or prompt…"
          className={inputCls}
          value={q}
          onChange={(e) => setFilter("q", e.target.value)}
        />
      </div>

      {failure && (
        <div role="alert" className="border border-lcars-red text-lcars-red font-mono text-sm p-2 break-words">
          {orders ? "Refresh failed, showing last data: " : ""}
          {errorDetail(failure)}
        </div>
      )}

      {!orders ? (
        !failure && <div className="text-lcars-muted font-mono text-sm animate-pulse p-4">── RETRIEVING ──</div>
      ) : orders.length === 0 ? (
        <div className="text-lcars-muted font-mono text-sm p-4">NO ORDERS ON RECORD</div>
      ) : attention.length === 0 && rows.length === 0 ? (
        <div className="text-lcars-muted font-mono text-sm p-4">No orders match</div>
      ) : (
        <>
          {attention.length > 0 && (
            <div className="bg-lcars-panel border border-lcars-red">
              <h2 className={`${headingCls} text-lcars-red`}>Needs attention · {attention.length}</h2>
              <Rows orders={attention} projectName={projectName} from={location.search} />
            </div>
          )}
          {rows.length > 0 && (
            <div className="bg-lcars-panel border border-lcars-border">
              {attention.length > 0 && <h2 className={`${headingCls} text-lcars-orange`}>Upcoming · {rows.length}</h2>}
              <Rows orders={rows} projectName={projectName} from={location.search} />
            </div>
          )}
        </>
      )}
    </div>
  );
}
