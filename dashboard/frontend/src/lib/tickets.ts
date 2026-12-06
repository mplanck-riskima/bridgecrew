/** Pure helpers for the Tickets view. */

import { minPacificLocal } from "./pacific";
import type { Project, Ticket, TicketStatus } from "./types";

export const ALL_STATUSES: TicketStatus[] = [
  "backlog",
  "new",
  "triaged",
  "in_progress",
  "waiting_owner",
  "resolved",
  "closed",
];

export type StatusFilter = "open" | TicketStatus;

export interface TicketGroup {
  projectId: string;
  name: string;
  archived: boolean;
  tickets: Ticket[];
  counts: Partial<Record<TicketStatus, number>>;
}

const isDone = (t: Ticket) => t.status === "resolved" || t.status === "closed";

export function filterTickets(tickets: Ticket[], filter: StatusFilter): Ticket[] {
  return tickets.filter((t) => (filter === "open" ? !isDone(t) : t.status === filter));
}

export function groupByProject(tickets: Ticket[], projects: Project[]): TicketGroup[] {
  const byId = new Map(projects.map((p) => [p.project_id, p]));
  const groups = new Map<string, TicketGroup>();
  // Newest first; inserting in this order also orders the groups by their newest ticket.
  const sorted = [...tickets].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  for (const ticket of sorted) {
    const project = byId.get(ticket.project_id);
    const projectId = project?.project_id ?? "";
    let group = groups.get(projectId);
    if (!group) {
      group = {
        projectId,
        name: project?.name ?? "Unknown project",
        archived: project?.status === "archived",
        tickets: [],
        counts: {},
      };
      groups.set(projectId, group);
    }
    group.tickets.push(ticket);
    group.counts[ticket.status] = (group.counts[ticket.status] ?? 0) + 1;
  }
  return [...groups.values()];
}

export function sourceLabel(t: Ticket): string {
  if (t.source_type === "external") return `External: ${t.source_id ?? "unknown"}`;
  if (t.source_type === "group") return "WhatsApp group";
  if (t.source_type === "dm") return "WhatsApp DM";
  return t.created_by === "dashboard" ? "Dashboard" : "Discord";
}

export function workMode(t: Ticket, archived: boolean): "none" | "work" | "rerun" {
  if (archived || !t.project_id || isDone(t)) return "none";
  return t.status === "in_progress" && t.related_order_id ? "rerun" : "work";
}

/** The backend's `detail` string from an api.ts `Error("<status>: <body>")`, else the message. */
export function errorDetail(e: unknown): string {
  const message = e instanceof Error ? e.message : String(e);
  try {
    const detail = JSON.parse(message.replace(/^\d{3}: /, ""))?.detail;
    if (typeof detail === "string") return detail;
  } catch {
    // not a JSON body
  }
  return message;
}

/** `local` is a datetime-local value read as Pacific wall-clock. */
export function canSchedule(local: string): boolean {
  return local !== "" && local >= minPacificLocal();
}
