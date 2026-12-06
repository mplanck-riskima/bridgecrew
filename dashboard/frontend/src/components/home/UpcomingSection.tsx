import { Link } from "react-router";
import { upcomingOrders } from "@/lib/home";
import { formatPacific } from "@/lib/pacific";
import type { Order, Project } from "@/lib/types";
import { Failure, Loading, Note, Panel, rowCls } from "./Section";

interface Props {
  orders?: Order[];
  projects?: Project[];
  error: unknown;
}

export default function UpcomingSection({ orders, projects, error }: Props) {
  const upcoming = upcomingOrders(orders ?? []);

  return (
    <Panel label="Upcoming orders">
      {error ? <Failure error={error} /> : null}
      {!orders && !error && <Loading />}
      {orders && upcoming.length === 0 && !error && <Note>No upcoming orders</Note>}
      {upcoming.map((o) => (
        <Link key={o.id} to={`/orders/${o.id}`} className={rowCls}>
          <span className="text-sm text-lcars-text break-words min-w-0">
            <span className="text-lcars-amber">{formatPacific(o.next_run_at as string)}</span> {o.name}
          </span>
          <span className="text-xs text-lcars-muted">
            {projects?.find((p) => p.project_id === o.project_id)?.name ?? ""}
          </span>
        </Link>
      ))}
    </Panel>
  );
}
