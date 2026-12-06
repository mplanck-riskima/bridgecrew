import { describe, expect, it } from "vitest";
import { backlog, needsAction, recentActivity, troubledOrders, upcomingOrders } from "./home";
import type { Order, Project, Ticket } from "./types";

const now = new Date("2026-12-06T12:00:00Z");
const ago = (minutes: number) => new Date(now.getTime() - minutes * 60_000).toISOString();
const HOUR = 60;
const DAY = 24 * HOUR;

const projects = [
  { project_id: "p1", name: "mappa", status: "active" },
  { project_id: "old", name: "gone", status: "archived" },
] as Project[];

let n = 0;
function ticket(over: Partial<Ticket> = {}): Ticket {
  n += 1;
  return {
    id: `t${n}`,
    project_id: "p1",
    title: `Ticket ${n}`,
    body: "",
    status: "triaged",
    reporter: { name: "", phone: "" },
    source_type: "dm",
    last_dispatched_at: ago(1),
    history: [],
    reply_drafts: [],
    created_at: ago(DAY),
    updated_at: ago(DAY),
    ...over,
  };
}

const draft = (status: Ticket["reply_drafts"][number]["status"], minutes: number) => ({
  id: "d",
  text: "hi",
  status,
  created_at: ago(minutes),
});
const entry = (kind: string, minutes: number, status?: Ticket["status"]) => ({
  at: ago(minutes),
  kind,
  text: "",
  status: status ?? null,
});
const rows = (tickets: Ticket[]) => needsAction(tickets, projects, now).flatMap((g) => g.rows);
const reasons = (t: Ticket) => rows([t]).map((r) => r.reason);

describe("needsAction", () => {
  it("lists tickets waiting on the owner", () => {
    const t = ticket({ status: "waiting_owner", history: [entry("status", 30, "waiting_owner")] });
    expect(rows([t])).toMatchObject([{ reason: "needs your call", since: ago(30) }]);
  });

  it("lists pending drafts, and says when one has expired", () => {
    expect(reasons(ticket({ reply_drafts: [draft("pending", 5 * HOUR)] }))).toEqual(["approve in Discord"]);
    expect(reasons(ticket({ reply_drafts: [draft("pending", 49 * HOUR)] }))).toEqual(["draft expired"]);
  });

  it("keeps a draft on a resolved ticket but not on a closed one", () => {
    const reply_drafts = [draft("pending", HOUR)];
    expect(reasons(ticket({ status: "resolved", reply_drafts }))).toEqual(["approve in Discord"]);
    expect(reasons(ticket({ status: "closed", reply_drafts }))).toEqual([]);
  });

  it("drops a draft once a later reply was sent", () => {
    const t = ticket({ reply_drafts: [draft("pending", 2 * HOUR)], history: [entry("reply", HOUR)] });
    expect(reasons(t)).toEqual([]);
  });

  it("flags uncertain and stuck sends", () => {
    expect(reasons(ticket({ reply_drafts: [draft("sending", 9)] }))).toEqual([]);
    expect(reasons(ticket({ reply_drafts: [draft("sending", 11)] }))).toEqual(["check WhatsApp"]);
    expect(reasons(ticket({ reply_drafts: [draft("send_unknown", 1)] }))).toEqual(["check WhatsApp"]);
  });

  it("flags an unknown direct reply until a later reply", () => {
    expect(reasons(ticket({ history: [entry("reply_unknown", HOUR)] }))).toEqual(["check WhatsApp"]);
    const later = ticket({ history: [entry("reply_unknown", HOUR), entry("reply", 10)] });
    expect(reasons(later)).toEqual([]);
  });

  it("flags WhatsApp tickets never sent to an agent after an hour", () => {
    const stuck = (minutes: number, source_type: Ticket["source_type"] = "dm") =>
      reasons(ticket({ status: "new", last_dispatched_at: null, created_at: ago(minutes), source_type }));
    expect(stuck(61)).toEqual(["not sent to an agent"]);
    expect(stuck(59)).toEqual([]);
    expect(stuck(61, "discord")).toEqual([]);
  });

  it("shows a ticket once when several rules match", () => {
    const t = ticket({ status: "waiting_owner", reply_drafts: [draft("pending", HOUR)] });
    expect(reasons(t)).toEqual(["needs your call"]);
  });

  it("puts the longest waiting first", () => {
    const young = ticket({ status: "waiting_owner", feature_name: "a", history: [entry("status", HOUR, "waiting_owner")] });
    const old = ticket({ status: "waiting_owner", feature_name: "b", history: [entry("status", DAY, "waiting_owner")] });
    expect(needsAction([young, old], projects, now).map((g) => g.feature)).toEqual(["b", "a"]);
  });
});

describe("backlog", () => {
  it("lists every backlog ticket, newest first", () => {
    const all = Array.from({ length: 60 }, (_, i) => ticket({ status: "backlog", created_at: ago(100 - i) }));
    const listed = backlog(all, projects).flatMap((g) => g.rows);
    expect(listed).toHaveLength(60);
    expect(listed[0]!.ticket.id).toBe(all[59]!.id);
  });
});

describe("recentActivity", () => {
  it("shows each ticket active in the last 7 days once, with its latest event", () => {
    const recent = ticket({ history: [entry("created", 8 * DAY), entry("note", 6 * DAY)] });
    const stale = ticket({ history: [entry("note", 8 * DAY)] });
    const got = recentActivity([recent, stale], projects, now).flatMap((g) => g.rows);
    expect(got).toMatchObject([{ ticket: { id: recent.id }, event: "note", at: ago(6 * DAY) }]);
  });

  it("describes a status change", () => {
    const t = ticket({ history: [entry("status", HOUR, "waiting_owner")] });
    expect(recentActivity([t], projects, now)[0]!.rows[0]!.event).toBe("now waiting owner");
  });
});

describe("incomplete data", () => {
  it("reads old tickets as having no feature", () => {
    const old = ticket({ status: "backlog" });
    delete (old as Partial<Ticket>).reply_drafts;
    delete old.last_dispatched_at;
    expect(() => needsAction([old], projects, now)).not.toThrow();
    expect(backlog([old], projects)[0]!.feature).toBe("");
  });

  it("keeps tickets of unknown projects and drops archived ones", () => {
    const orphan = ticket({ status: "backlog", project_id: "nope" });
    const archived = ticket({ status: "backlog", project_id: "old" });
    const groups = backlog([orphan, archived], projects);
    expect(groups.map((g) => g.project)).toEqual(["Unknown project"]);
  });
});

const order = (over: Partial<Order>) => ({ id: "o", name: "o", enabled: true, cron_expr: "", ...over }) as Order;

describe("orders", () => {
  it("picks the ones that need attention", () => {
    const orders = [
      order({ id: "a", cron_expr: "0 1 * * *", last_status: "failed" }),
      order({ id: "b", cron_expr: "0 1 * * *", last_status: "failed", enabled: false }),
      order({ id: "c", run_at: ago(HOUR), enabled: false, last_status: "missed" }),
      order({ id: "d", run_at: ago(HOUR), enabled: false, last_status: "skipped" }),
      order({ id: "e", cron_expr: "0 1 * * *", last_status: "skipped" }),
    ];
    expect(troubledOrders(orders).map((o) => o.id)).toEqual(["a", "c", "d"]);
  });

  it("lists upcoming runs soonest first", () => {
    const orders = [
      order({ id: "later", next_run_at: "2026-12-08T00:00:00Z" }),
      order({ id: "none", next_run_at: null }),
      order({ id: "off", enabled: false, next_run_at: "2026-12-07T00:00:00Z" }),
      order({ id: "soon", next_run_at: "2026-12-07T00:00:00Z" }),
    ];
    expect(upcomingOrders(orders).map((o) => o.id)).toEqual(["soon", "later"]);
  });
});
