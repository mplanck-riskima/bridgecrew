import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import ActivitySection from "@/components/home/ActivitySection";
import UpcomingSection from "@/components/home/UpcomingSection";
import WaitingSection from "@/components/home/WaitingSection";
import TicketPanel from "@/components/tickets/TicketPanel";
import { api } from "@/lib/api";
import { errorDetail } from "@/lib/tickets";

const REFRESH_MS = 30_000;

export default function Dashboard() {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const tickets = useQuery({ queryKey: ["tickets", null], queryFn: () => api.getTickets(), refetchInterval: REFRESH_MS });
  const projects = useQuery({ queryKey: ["allProjects"], queryFn: api.getAllProjects, refetchInterval: REFRESH_MS });
  const orders = useQuery({ queryKey: ["orders"], queryFn: api.getOrders, refetchInterval: REFRESH_MS });

  const ticketError = tickets.error ?? projects.error;
  const failure = ticketError ?? orders.error;
  const selected = tickets.data?.find((t) => t.id === selectedId);
  const projectOfSelected = projects.data?.find((p) => p.project_id === selected?.project_id);

  return (
    <div className="space-y-5">
      <div className="flex items-center gap-4">
        <div className="h-px flex-1 bg-lcars-orange opacity-40" />
        <h1 className="text-lcars-orange font-mono text-xs tracking-[0.3em] uppercase">
          Main Bridge — Status Report
        </h1>
        <div className="h-px flex-1 bg-lcars-orange opacity-40" />
      </div>

      <WaitingSection
        tickets={tickets.data}
        projects={projects.data}
        orders={orders.data}
        error={failure}
        onSelect={setSelectedId}
      />
      <ActivitySection tickets={tickets.data} projects={projects.data} error={ticketError} onSelect={setSelectedId} />
      <UpcomingSection orders={orders.data} projects={projects.data} error={orders.error} />

      {selected && (
        <TicketPanel
          key={selected.id}
          ticket={selected}
          orders={orders.data ?? []}
          projectName={projectOfSelected?.name ?? "Unknown project"}
          archived={projectOfSelected?.status === "archived"}
          refreshError={failure ? errorDetail(failure) : null}
          onClose={() => setSelectedId(null)}
        />
      )}
    </div>
  );
}
