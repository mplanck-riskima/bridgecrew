/** What appears on the home page, and in what order. Pure functions. */

import type { Order, Project, Ticket } from "./types";

export type Reason =
  | "needs your call"
  | "approve in Discord"
  | "draft expired"
  | "check WhatsApp"
  | "not sent to an agent"
  | "backlog";

export interface TicketRow {
  ticket: Ticket;
  reason: Reason;
  since: string;
}

export interface ActivityRow {
  ticket: Ticket;
  event: string;
  at: string;
}

export interface FeatureGroup<T> {
  key: string;
  project: string;
  /** "" when the ticket has no feature. */
  feature: string;
  rows: T[];
}

const MINUTE = 60_000;
const DRAFT_TTL = 48 * 60 * MINUTE; // matches the backend's approval limit
const STUCK_SENDING = 10 * MINUTE;
const UNDISPATCHED = 60 * MINUTE;
const RECENT = 7 * 24 * 60 * MINUTE;

const time = (iso: string) => Date.parse(iso);

const latest = (t: Ticket, match: (h: Ticket["history"][number]) => boolean) =>
  (t.history ?? []).filter(match).sort((a, b) => time(b.at) - time(a.at))[0];

/** Why this ticket needs the owner now, or null. The first matching rule wins. */
function attention(t: Ticket, now: Date): TicketRow | null {
  const row = (reason: Reason, since: string) => ({ ticket: t, reason, since });
  if (t.status === "waiting_owner") {
    return row("needs your call", latest(t, (h) => h.status === "waiting_owner")?.at ?? t.updated_at);
  }
  if (t.status === "closed") return null;

  const sent = latest(t, (h) => h.kind === "reply");
  const live = (at: string) => !sent || time(sent.at) <= time(at);
  const age = (at: string) => now.getTime() - time(at);
  const drafts = (t.reply_drafts ?? []).filter((d) => live(d.created_at));

  const pending = drafts.find((d) => d.status === "pending");
  if (pending) {
    const expired = age(pending.created_at) > DRAFT_TTL;
    return row(expired ? "draft expired" : "approve in Discord", pending.created_at);
  }
  const unsure = drafts.find(
    (d) => d.status === "send_unknown" || (d.status === "sending" && age(d.created_at) > STUCK_SENDING),
  );
  if (unsure) return row("check WhatsApp", unsure.created_at);
  const unknown = latest(t, (h) => h.kind === "reply_unknown");
  if (unknown && live(unknown.at)) return row("check WhatsApp", unknown.at);

  const fromWhatsApp = t.source_type === "group" || t.source_type === "dm";
  if (fromWhatsApp && t.status === "new" && !t.last_dispatched_at && age(t.created_at) > UNDISPATCHED) {
    return row("not sent to an agent", t.created_at);
  }
  return null;
}

/** Group already-sorted rows; groups come out in the order of their first row. */
function groupRows<T extends { ticket: Ticket }>(rows: T[], projects: Project[]): FeatureGroup<T>[] {
  const byId = new Map(projects.map((p) => [p.project_id, p]));
  const groups = new Map<string, FeatureGroup<T>>();
  for (const row of rows) {
    const project = byId.get(row.ticket.project_id);
    if (project?.status === "archived") continue;
    const name = project?.name ?? "Unknown project";
    const feature = row.ticket.feature_name ?? "";
    const key = JSON.stringify([name, feature]);
    const group = groups.get(key) ?? { key, project: name, feature, rows: [] };
    group.rows.push(row);
    groups.set(key, group);
  }
  return [...groups.values()];
}

export function needsAction(tickets: Ticket[], projects: Project[], now: Date): FeatureGroup<TicketRow>[] {
  const rows = tickets
    .map((t) => attention(t, now))
    .filter((r): r is TicketRow => r !== null)
    .sort((a, b) => time(a.since) - time(b.since));
  return groupRows(rows, projects);
}

export function backlog(tickets: Ticket[], projects: Project[]): FeatureGroup<TicketRow>[] {
  const rows = tickets
    .filter((t) => t.status === "backlog")
    .map((t) => ({ ticket: t, reason: "backlog" as const, since: t.created_at }))
    .sort((a, b) => time(b.since) - time(a.since));
  return groupRows(rows, projects);
}

const EVENTS: Record<string, string> = {
  created: "created",
  message: "new message",
  note: "note",
  work: "work started",
  work_failed: "work failed",
  reply: "reply sent",
  reply_unknown: "reply may not have sent",
  draft_rejected: "draft rejected",
  link: "order linked",
  repeat: "reported again",
};

function describe(h: Ticket["history"][number]): string {
  if (h.status) return `now ${h.status.replace(/_/g, " ")}`;
  return EVENTS[h.kind] ?? h.kind.replace(/_/g, " ");
}

export function recentActivity(tickets: Ticket[], projects: Project[], now: Date): FeatureGroup<ActivityRow>[] {
  const rows: ActivityRow[] = [];
  for (const ticket of tickets) {
    const last = latest(ticket, () => true);
    if (!last || now.getTime() - time(last.at) > RECENT) continue;
    rows.push({ ticket, event: describe(last), at: last.at });
  }
  rows.sort((a, b) => time(b.at) - time(a.at));
  return groupRows(rows, projects);
}

export function troubledOrders(orders: Order[]): Order[] {
  return orders.filter((o) => {
    const oneOff = Boolean(o.run_at);
    if (o.last_status === "skipped") return oneOff;
    if (o.last_status !== "failed" && o.last_status !== "missed") return false;
    return oneOff || o.enabled;
  });
}

export function upcomingOrders(orders: Order[]): Order[] {
  return orders
    .filter((o) => o.enabled && o.next_run_at)
    .sort((a, b) => time(a.next_run_at as string) - time(b.next_run_at as string));
}
