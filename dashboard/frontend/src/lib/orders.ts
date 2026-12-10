/** Sorting, filtering and form logic for the Orders list and order page. */

import cronstrue from "cronstrue";
import { troubledOrders } from "./home";
import { toPacificLocal } from "./pacific";
import type { Order, Project } from "./types";

export type StatusView = "active" | "paused" | "finished" | "all";

export interface ListFilter {
  status: StatusView;
  /** "" = all projects, "none" = orders without a project. */
  project: string;
  q: string;
}

export interface OrderForm {
  name: string;
  project_id: string;
  prompt: string;
  prompt_template_id: string;
  discord_channel_id: string;
  cron_expr: string;
  mode: "cron" | "once";
  run_at_local: string;
  feature_name: string;
}

export const EMPTY_FORM: OrderForm = {
  name: "",
  project_id: "",
  prompt: "",
  prompt_template_id: "",
  discord_channel_id: "",
  cron_expr: "",
  mode: "cron",
  run_at_local: "",
  feature_name: "",
};

export const isOnce = (o: Order) => !!o.run_at;

export const isFinished = (o: Order) =>
  isOnce(o) && (!!o.completed_at || o.last_status === "missed" || o.last_status === "superseded");

const time = (iso: string | null | undefined, fallback: number) => (iso ? Date.parse(iso) : fallback);
const byName = (a: Order, b: Order) => a.name.localeCompare(b.name);

function byNextRun(a: Order, b: Order): number {
  const x = time(a.next_run_at, Number.MAX_SAFE_INTEGER);
  const y = time(b.next_run_at, Number.MAX_SAFE_INTEGER);
  return x - y || byName(a, b);
}

const ranAt = (o: Order) => time(o.completed_at ?? o.last_run ?? o.run_at, 0);
const lastTried = (o: Order) => time(o.last_run ?? o.run_at, 0);

export function listOrders(orders: Order[], f: ListFilter): { attention: Order[]; rows: Order[] } {
  const q = f.q.trim().toLowerCase();
  const matching = orders.filter(
    (o) =>
      (!f.project || (f.project === "none" ? !o.project_id : o.project_id === f.project)) &&
      (!q || o.name.toLowerCase().includes(q) || (o.prompt ?? "").toLowerCase().includes(q)),
  );

  if (f.status === "paused") {
    return { attention: [], rows: matching.filter((o) => !o.enabled && !isFinished(o)).sort(byName) };
  }
  if (f.status === "finished") {
    return { attention: [], rows: matching.filter(isFinished).sort((a, b) => ranAt(b) - ranAt(a)) };
  }
  if (f.status === "all") return { attention: [], rows: [...matching].sort(byNextRun) };

  const attention = troubledOrders(matching).sort((a, b) => lastTried(b) - lastTried(a));
  const rows = matching
    .filter((o) => o.enabled && !isFinished(o) && !attention.includes(o))
    .sort(byNextRun);
  return { attention, rows };
}

function describeCron(expr: string): string | null {
  if (!expr.trim()) return null;
  try {
    return cronstrue.toString(expr, { use24HourTimeFormat: false });
  } catch {
    return null;
  }
}

export function scheduleLabel(o: Order): string {
  return isOnce(o) ? "one-time" : (describeCron(o.cron_expr) ?? o.cron_expr);
}

export function stateLabel(o: Order): "Done" | "Missed" | "Superseded" | "Enabled" | "Paused" {
  if (isOnce(o) && o.last_status === "missed") return "Missed";
  if (isOnce(o) && o.last_status === "superseded") return "Superseded";
  if (isOnce(o) && o.completed_at) return "Done";
  return o.enabled ? "Enabled" : "Paused";
}

export function resultLabel(o: Order): string {
  if (o.last_status === "dispatched") return "ok";
  return o.last_status === "unknown" ? "—" : o.last_status;
}

export function formFromOrder(o: Order): OrderForm {
  return {
    name: o.name,
    project_id: o.project_id ?? "",
    prompt: o.prompt ?? "",
    prompt_template_id: o.prompt_template_id ?? "",
    discord_channel_id: o.discord_channel_id ?? "",
    cron_expr: o.cron_expr ?? "",
    mode: isOnce(o) ? "once" : "cron",
    run_at_local: o.run_at ? toPacificLocal(new Date(o.run_at)) : "",
    feature_name: o.feature_name ?? "",
  };
}

/** Adds the fields that differ between what was shown and what the user made it. */
export function recordEdits(edits: Partial<OrderForm>, shown: OrderForm, next: OrderForm): Partial<OrderForm> {
  const changed = (Object.keys(next) as (keyof OrderForm)[]).filter((k) => next[k] !== shown[k]);
  return { ...edits, ...Object.fromEntries(changed.map((k) => [k, next[k]])) };
}

export function isDirty(form: OrderForm, original?: Order, blank: OrderForm = EMPTY_FORM): boolean {
  const base = original ? formFromOrder(original) : blank;
  return (Object.keys(base) as (keyof OrderForm)[]).some((k) => form[k] !== base[k]);
}

/** Whether the one-time run time differs from the stored one. */
const timeChanged = (form: OrderForm, original?: Order) =>
  !original?.run_at || form.run_at_local !== toPacificLocal(new Date(original.run_at));

export function isFormValid(form: OrderForm, original: Order | undefined, minLocal: string): boolean {
  if (!form.name || !form.prompt) return false;
  if (form.mode === "cron") return describeCron(form.cron_expr) !== null;
  if (!form.run_at_local) return false;
  return !timeChanged(form, original) || form.run_at_local >= minLocal;
}

function fields(form: OrderForm, original?: Order) {
  const { mode, run_at_local, cron_expr, ...rest } = form;
  if (mode === "cron") return { ...rest, cron_expr, run_at: "" };
  // Unchanged: resend the stored UTC value. A new naive value is read as Pacific by the backend.
  const run_at = timeChanged(form, original) ? run_at_local : (original!.run_at as string);
  return { ...rest, cron_expr: "", run_at };
}

export function toCreatePayload(form: OrderForm) {
  return { ...fields(form), enabled: true };
}

/** Never sends `enabled` (it may have changed elsewhere), except to revive a finished one-time order. */
export function toUpdatePayload(form: OrderForm, original: Order): Partial<Order> {
  const payload = fields(form, original);
  const revive = form.mode === "once" && isFinished(original) && timeChanged(form, original);
  return revive ? { ...payload, enabled: true } : payload;
}

/** The starting form for a new order, optionally already on a project (and that project's thread). */
export function newOrderForm(projectId: string | null, projects: Project[]): OrderForm {
  return projectId ? pickProject(EMPTY_FORM, projectId, projects) : EMPTY_FORM;
}

/** The user's edits applied to the newest copy of the order, which may have run or changed since it was shown. */
export function toSavePayload(edits: Partial<OrderForm>, latest: Order): Partial<Order> {
  return toUpdatePayload({ ...formFromOrder(latest), ...edits }, latest);
}

export function pickProject(form: OrderForm, projectId: string, projects: Project[]): OrderForm {
  const channelOf = (id: string) => projects.find((p) => p.project_id === id)?.discord_channel_id ?? "";
  const next = channelOf(projectId);
  const wasProjectChannel = form.discord_channel_id === channelOf(form.project_id);
  const discord_channel_id = next || (wasProjectChannel ? "" : form.discord_channel_id);
  return { ...form, project_id: projectId, discord_channel_id };
}
