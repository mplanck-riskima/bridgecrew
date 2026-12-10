import { Link } from "react-router";
import { isFinished, resultLabel, scheduleLabel } from "@/lib/orders";
import { formatPacific } from "@/lib/pacific";
import type { Order } from "@/lib/types";

const RESULT_COLORS: Record<string, string> = {
  dispatched: "text-lcars-green",
  failed: "text-lcars-red",
  missed: "text-lcars-red",
  skipped: "text-lcars-amber",
  superseded: "text-lcars-amber",
};

const headingCls = "px-3 py-1 border-b border-lcars-border text-xs font-mono tracking-[0.2em] uppercase";

interface Props {
  attention: Order[];
  rows: Order[];
  projectName: (id: string) => string;
  /** Full path the order page's back link returns to, e.g. "/orders?status=paused". */
  back: string;
  showProject?: boolean;
}

function Rows({ orders, projectName, back, showProject }: Omit<Props, "attention" | "rows"> & { orders: Order[] }) {
  const grid = showProject
    ? "sm:grid-cols-[13rem_minmax(0,2fr)_minmax(0,1fr)_minmax(0,1.5fr)_5rem]"
    : "sm:grid-cols-[13rem_minmax(0,2fr)_minmax(0,1.5fr)_5rem]";
  return (
    <div className="divide-y divide-lcars-border">
      {orders.map((o) => {
        const when = isFinished(o) ? (o.completed_at ?? o.last_run ?? o.run_at) : o.enabled ? o.next_run_at : null;
        return (
          <Link
            key={o.id}
            to={`/orders/${o.id}`}
            state={{ back }}
            className={`flex flex-col sm:grid ${grid} sm:items-center gap-x-3 gap-y-0.5 px-3 py-2 text-xs font-mono hover:bg-lcars-border/30 transition-colors`}
          >
            <span className="text-lcars-amber">{when ? formatPacific(when) : "—"}</span>
            <span className="text-lcars-text text-sm break-words sm:truncate" title={o.name}>{o.name}</span>
            {showProject && <span className="text-lcars-cyan truncate">{projectName(o.project_id)}</span>}
            <span className="text-lcars-muted truncate" title={scheduleLabel(o)}>{scheduleLabel(o)}</span>
            <span className={RESULT_COLORS[o.last_status] ?? "text-lcars-muted"}>{resultLabel(o)}</span>
          </Link>
        );
      })}
    </div>
  );
}

/** The "Needs attention" and "Upcoming" panels of order rows, shared by the list and project tab. */
export default function OrderGroups({ attention, rows, projectName, back, showProject = true }: Props) {
  return (
    <>
      {attention.length > 0 && (
        <div className="bg-lcars-panel border border-lcars-red">
          <h2 className={`${headingCls} text-lcars-red`}>Needs attention · {attention.length}</h2>
          <Rows orders={attention} projectName={projectName} back={back} showProject={showProject} />
        </div>
      )}
      {rows.length > 0 && (
        <div className="bg-lcars-panel border border-lcars-border">
          {attention.length > 0 && <h2 className={`${headingCls} text-lcars-orange`}>Upcoming · {rows.length}</h2>}
          <Rows orders={rows} projectName={projectName} back={back} showProject={showProject} />
        </div>
      )}
    </>
  );
}
