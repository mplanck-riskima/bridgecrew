import { recentActivity } from "@/lib/home";
import type { Project, Ticket } from "@/lib/types";
import { formatRelativeTime } from "@/lib/utils";
import { Failure, Groups, Loading, Note, Panel, rowCls } from "./Section";

interface Props {
  tickets?: Ticket[];
  projects?: Project[];
  error: unknown;
  onSelect: (ticketId: string) => void;
}

export default function ActivitySection({ tickets, projects, error, onSelect }: Props) {
  const ready = tickets && projects;
  const groups = ready ? recentActivity(tickets, projects, new Date()) : [];

  return (
    <Panel label="Recent ticket activity">
      {error ? <Failure error={error} /> : null}
      {!ready && !error && <Loading />}
      {ready && groups.length === 0 && !error && <Note>No ticket activity this week</Note>}
      <Groups
        groups={groups}
        row={({ ticket, event, at }) => (
          <button key={ticket.id} type="button" className={rowCls} onClick={() => onSelect(ticket.id)}>
            <span className="text-sm text-lcars-text break-words min-w-0">{ticket.title}</span>
            <span className="text-xs text-lcars-muted">
              {event} · {formatRelativeTime(at)}
            </span>
          </button>
        )}
      />
    </Panel>
  );
}
