import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import StatusBadge from "@/components/StatusBadge";
import { api } from "@/lib/api";
import { ALL_STATUSES, errorDetail, filterTickets, groupByProject, sourceLabel } from "@/lib/tickets";
import type { StatusFilter } from "@/lib/tickets";
import type { Order, Ticket } from "@/lib/types";
import { capitalize, formatRelativeTime } from "@/lib/utils";
import NewTicketForm from "./NewTicketForm";
import { inputCls, LinkedOrder, primaryBtn } from "./shared";
import TicketPanel from "./TicketPanel";

const REFRESH_MS = 30_000;

function Rows({ tickets, orders, onSelect }: { tickets: Ticket[]; orders: Order[]; onSelect: (id: string) => void }) {
  if (tickets.length === 0) {
    return <div className="text-lcars-muted font-mono text-xs p-3">No tickets match this filter</div>;
  }
  return (
    <div className="divide-y divide-lcars-border">
      {tickets.map((t) => (
        <button
          key={t.id}
          type="button"
          onClick={() => onSelect(t.id)}
          className="w-full text-left px-3 py-2 hover:bg-lcars-border/30 transition-colors"
        >
          <span className="flex items-start justify-between gap-3">
            <span className="text-lcars-text font-mono text-sm break-words min-w-0">{t.title}</span>
            <StatusBadge status={t.status} />
          </span>
          <span className="flex flex-wrap gap-x-4 mt-1 text-xs font-mono text-lcars-muted">
            <span>{sourceLabel(t)}</span>
            <span className="break-all">{t.reporter.name || t.reporter.phone || "unknown reporter"}</span>
            <span>{formatRelativeTime(t.created_at)}</span>
            <LinkedOrder ticket={t} orders={orders} />
          </span>
        </button>
      ))}
    </div>
  );
}

/** Ticket list with filter, detail panel and New ticket; `projectId` limits it to one project. */
export default function TicketList({ projectId }: { projectId?: string }) {
  const [filter, setFilter] = useState<StatusFilter>("open");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

  const ticketsQuery = useQuery({
    queryKey: ["tickets", projectId ?? null],
    queryFn: () => api.getTickets(projectId),
    refetchInterval: REFRESH_MS,
  });
  const projectsQuery = useQuery({
    queryKey: ["allProjects"],
    queryFn: api.getAllProjects,
    refetchInterval: REFRESH_MS,
  });
  const ordersQuery = useQuery({ queryKey: ["orders"], queryFn: api.getOrders, refetchInterval: REFRESH_MS });

  const failure = ticketsQuery.error ?? projectsQuery.error ?? ordersQuery.error;
  const tickets = ticketsQuery.data;
  const projects = projectsQuery.data;

  // Without projects every ticket would look like "Unknown project", so wait for both.
  if (!tickets || !projects) {
    return failure ? (
      <div className="text-lcars-red font-mono text-sm p-4 break-words">{errorDetail(failure)}</div>
    ) : (
      <div className="text-lcars-muted font-mono text-sm animate-pulse p-4">── RETRIEVING ──</div>
    );
  }

  const orders = ordersQuery.data ?? [];
  const refreshError = failure ? errorDetail(failure) : null;
  const projectOf = (id: string) => projects.find((p) => p.project_id === id);
  const canFile = !projectId || projectOf(projectId)?.status !== "archived";
  // Looked up in the unfiltered data so the panel survives filter and status changes.
  const selected = tickets.find((t) => t.id === selectedId);
  const groups = groupByProject(tickets, projects);

  const toggle = (id: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <select
          aria-label="Status filter"
          className={`${inputCls} max-w-[14rem]`}
          value={filter}
          onChange={(e) => setFilter(e.target.value as StatusFilter)}
        >
          <option value="open">Open</option>
          {ALL_STATUSES.map((s) => (
            <option key={s} value={s}>{capitalize(s)}</option>
          ))}
        </select>
        {canFile && !creating && (
          <button className={primaryBtn} onClick={() => setCreating(true)}>+ New Ticket</button>
        )}
      </div>

      {refreshError && (
        <div role="alert" className="border border-lcars-red text-lcars-red font-mono text-sm p-2 break-words">
          Refresh failed, showing last data: {refreshError}
        </div>
      )}

      {canFile && creating && (
        <NewTicketForm
          key={projectId ?? ""}
          projects={projects.filter((p) => p.status !== "archived")}
          initialProjectId={projectId}
          onClose={() => setCreating(false)}
        />
      )}

      {tickets.length === 0 ? (
        <div className="text-lcars-muted font-mono text-sm p-4">NO TICKETS ON RECORD</div>
      ) : projectId ? (
        <div className="bg-lcars-panel border border-lcars-border">
          <Rows
            tickets={filterTickets(groups.flatMap((g) => g.tickets), filter)}
            orders={orders}
            onSelect={setSelectedId}
          />
        </div>
      ) : (
        groups.map((g) => {
          const open = !collapsed.has(g.projectId);
          return (
            <div key={g.projectId} className="bg-lcars-panel border border-lcars-border">
              <button
                type="button"
                aria-expanded={open}
                onClick={() => toggle(g.projectId)}
                className={`w-full flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-left ${open ? "border-b border-lcars-border" : ""}`}
              >
                <span className="text-lcars-cyan font-mono text-xs font-bold tracking-widest uppercase">
                  {open ? "▼" : "▶"} {g.name}
                </span>
                {g.archived && <span className="text-xs font-mono text-lcars-amber tracking-widest">ARCHIVED</span>}
                {ALL_STATUSES.filter((s) => g.counts[s]).map((s) => (
                  <span key={s} className="text-xs font-mono text-lcars-muted">
                    {capitalize(s)} {g.counts[s]}
                  </span>
                ))}
              </button>
              {open && <Rows tickets={filterTickets(g.tickets, filter)} orders={orders} onSelect={setSelectedId} />}
            </div>
          );
        })
      )}

      {selected && (
        <TicketPanel
          key={selected.id}
          ticket={selected}
          orders={orders}
          projectName={projectOf(selected.project_id)?.name ?? "Unknown project"}
          archived={projectOf(selected.project_id)?.status === "archived"}
          refreshError={refreshError}
          onClose={() => setSelectedId(null)}
        />
      )}
    </div>
  );
}
