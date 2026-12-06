import { Link } from "react-router";
import { backlog, needsAction, troubledOrders } from "@/lib/home";
import type { TicketRow } from "@/lib/home";
import type { Order, Project, Ticket } from "@/lib/types";
import { formatRelativeTime } from "@/lib/utils";
import { countRows, Failure, Groups, Loading, Note, Panel, rowCls } from "./Section";

interface Props {
  tickets?: Ticket[];
  projects?: Project[];
  orders?: Order[];
  error: unknown;
  onSelect: (ticketId: string) => void;
}

const subheadCls = "px-3 pt-2 text-xs font-mono font-bold tracking-widest text-lcars-text uppercase";

export default function WaitingSection({ tickets, projects, orders, error, onSelect }: Props) {
  const ready = tickets && projects;
  const urgent = ready ? needsAction(tickets, projects, new Date()) : [];
  const parked = ready ? backlog(tickets, projects) : [];
  const troubled = troubledOrders(orders ?? []);
  const urgentCount = countRows(urgent) + troubled.length;
  const total = urgentCount + countRows(parked);
  // "Nothing waiting" is only true when every feed actually arrived.
  const complete = Boolean(ready && orders);

  const row = ({ ticket, reason, since }: TicketRow) => (
    <button key={ticket.id} type="button" className={rowCls} onClick={() => onSelect(ticket.id)}>
      <span className="text-sm text-lcars-text break-words min-w-0">{ticket.title}</span>
      <span className={`text-xs ${reason === "backlog" ? "text-lcars-muted" : "text-lcars-amber"}`}>
        {reason} · {formatRelativeTime(since)}
      </span>
    </button>
  );

  return (
    <Panel label="Waiting on you" count={total}>
      {error ? <Failure error={error} /> : null}
      {!complete && !error && <Loading />}
      {complete && total === 0 && !error && <Note>Nothing waiting on you</Note>}

      {urgentCount > 0 && <h3 className={subheadCls}>Needs action</h3>}
      <Groups groups={urgent} row={row} />
      {troubled.length > 0 && (
        <div className="px-3 pt-2 text-xs font-mono tracking-widest text-lcars-cyan uppercase">Orders</div>
      )}
      {troubled.map((o) => (
        <Link key={o.id} to={`/orders/${o.id}`} className={rowCls}>
          <span className="text-sm text-lcars-text break-words min-w-0">Order "{o.name}"</span>
          <span className="text-xs text-lcars-red">
            {o.last_status}
            {o.last_run || o.run_at ? ` · ${formatRelativeTime((o.last_run || o.run_at) as string)}` : ""}
          </span>
        </Link>
      ))}

      {parked.length > 0 && <h3 className={subheadCls}>Backlog</h3>}
      <Groups groups={parked} row={row} />
    </Panel>
  );
}
