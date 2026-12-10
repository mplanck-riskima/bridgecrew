import { describe, expect, it } from "vitest";
import {
  EMPTY_FORM,
  formFromOrder,
  isDirty,
  isFormValid,
  listOrders,
  newOrderForm,
  pickProject,
  recordEdits,
  resultLabel,
  scheduleLabel,
  stateLabel,
  toCreatePayload,
  toSavePayload,
  toUpdatePayload,
} from "./orders";
import type { Order, Project } from "./types";

const now = new Date("2026-12-06T12:00:00Z");
const at = (hours: number) => new Date(now.getTime() + hours * 3_600_000).toISOString();

function cron(id: string, over: Partial<Order> = {}): Order {
  return {
    id,
    name: id,
    project_id: "",
    prompt: "do it",
    prompt_template_id: "",
    discord_channel_id: "",
    cron_expr: "0 9 * * *",
    enabled: true,
    last_run: null,
    last_status: "unknown",
    ...over,
  };
}
const once = (id: string, over: Partial<Order> = {}) =>
  cron(id, { cron_expr: "", run_at: at(-2), ...over });

const ids = (list: Order[]) => list.map((o) => o.id);
const all = { project: "", q: "" };

// Each test states the behaviour the list or order page relies on.
describe("listOrders", () => {
  it("active: soonest first, missing next run last", () => {
    const r = listOrders(
      [cron("b", { next_run_at: null }), cron("c", { next_run_at: at(2) }), cron("a", { next_run_at: at(1) })],
      { ...all, status: "active" },
    );
    expect(ids(r.rows)).toEqual(["a", "c", "b"]);
  });

  it("active: troubled orders only in attention, newest first", () => {
    const r = listOrders(
      [
        once("m", { enabled: false, completed_at: at(-1), last_status: "missed" }),
        cron("f", { last_status: "failed", last_run: at(-0.5) }),
      ],
      { ...all, status: "active" },
    );
    expect(ids(r.attention)).toEqual(["f", "m"]);
    expect(r.rows).toEqual([]);
  });

  it("splits paused from finished, finished newest first", () => {
    const list = [
      cron("p", { enabled: false }),
      once("old", { enabled: false, completed_at: at(-5) }),
      once("new", { enabled: false, completed_at: at(-1) }),
    ];
    expect(ids(listOrders(list, { ...all, status: "paused" }).rows)).toEqual(["p"]);
    expect(ids(listOrders(list, { ...all, status: "finished" }).rows)).toEqual(["new", "old"]);
    expect(listOrders(list, { ...all, status: "all" }).rows).toHaveLength(3);
  });

  it("filters by project and by name or prompt text", () => {
    const list = [cron("x", { project_id: "p1", prompt: "Check HEALTH" }), cron("y", { project_id: "" })];
    expect(ids(listOrders(list, { status: "all", project: "none", q: "" }).rows)).toEqual(["y"]);
    expect(ids(listOrders(list, { status: "all", project: "p1", q: "" }).rows)).toEqual(["x"]);
    expect(ids(listOrders(list, { status: "all", project: "", q: "health" }).rows)).toEqual(["x"]);
    expect(ids(listOrders(list, { status: "all", project: "", q: "Y" }).rows)).toEqual(["y"]);
  });
});

describe("labels", () => {
  it("describes schedule, state and result", () => {
    expect(scheduleLabel(once("a"))).toBe("one-time");
    expect(scheduleLabel(cron("a"))).toContain("09:00 AM");
    expect(scheduleLabel(cron("a", { cron_expr: "nonsense" }))).toBe("nonsense");
    expect(stateLabel(cron("a"))).toBe("Enabled");
    expect(stateLabel(cron("a", { enabled: false }))).toBe("Paused");
    expect(stateLabel(once("a", { completed_at: at(-1) }))).toBe("Done");
    expect(stateLabel(once("a", { completed_at: at(-1), last_status: "missed" }))).toBe("Missed");
    expect(stateLabel(once("a", { completed_at: at(-1), last_status: "superseded" }))).toBe("Superseded");
    expect(resultLabel(cron("a", { last_status: "dispatched" }))).toBe("ok");
    expect(resultLabel(cron("a"))).toBe("—");
    expect(resultLabel(cron("a", { last_status: "failed" }))).toBe("failed");
  });
});

describe("form", () => {
  const minLocal = "2026-12-06T05:00";

  it("is dirty only when something changed", () => {
    const o = cron("a");
    expect(isDirty(formFromOrder(o), o)).toBe(false);
    expect(isDirty({ ...formFromOrder(o), name: "z" }, o)).toBe(true);
    expect(isDirty(EMPTY_FORM)).toBe(false);
  });

  it("keeps only what the user touched, so other fields follow the server", () => {
    const shown = formFromOrder(cron("a"));
    const edits = recordEdits({}, shown, { ...shown, name: "mine" });
    expect(edits).toEqual({ name: "mine" });
    const fresh = formFromOrder(cron("a", { prompt: "changed elsewhere" }));
    expect({ ...fresh, ...edits }).toMatchObject({ name: "mine", prompt: "changed elsewhere" });
  });

  it("validates name, prompt and schedule", () => {
    const good = { ...EMPTY_FORM, name: "n", prompt: "p", cron_expr: "0 9 * * *" };
    expect(isFormValid(good, undefined, minLocal)).toBe(true);
    expect(isFormValid({ ...good, name: "" }, undefined, minLocal)).toBe(false);
    expect(isFormValid({ ...good, cron_expr: "nonsense" }, undefined, minLocal)).toBe(false);
    const oneTime = { ...good, mode: "once" as const, run_at_local: "2020-01-01T09:00" };
    expect(isFormValid(oneTime, undefined, minLocal)).toBe(false);
    const done = once("a", { enabled: false, completed_at: at(-1) });
    expect(isFormValid({ ...formFromOrder(done), name: "n2" }, done, minLocal)).toBe(true);
  });

  it("create sends one schedule kind and enables the order", () => {
    const form = { ...EMPTY_FORM, name: "n", prompt: "p", cron_expr: "0 9 * * *", run_at_local: "2027-01-01T09:00" };
    expect(toCreatePayload(form)).toMatchObject({ enabled: true, cron_expr: "0 9 * * *", run_at: "" });
    expect(toCreatePayload({ ...form, mode: "once" })).toMatchObject({ cron_expr: "", run_at: "2027-01-01T09:00" });
    expect(toCreatePayload(form)).not.toHaveProperty("mode");
  });

  it("update does not send enabled", () => {
    const o = cron("a");
    expect(toUpdatePayload(formFromOrder(o), o)).not.toHaveProperty("enabled");
  });

  it("unchanged one-time resends the stored run_at", () => {
    const o = once("a", { enabled: false, completed_at: at(-1) });
    expect(toUpdatePayload({ ...formFromOrder(o), name: "n2" }, o)).toMatchObject({ run_at: o.run_at, cron_expr: "" });
  });

  it("new time re-enables a finished one-time order", () => {
    const o = once("a", { enabled: false, completed_at: at(-1) });
    expect(toUpdatePayload({ ...formFromOrder(o), run_at_local: "2027-01-01T09:00" }, o)).toMatchObject({
      enabled: true,
      run_at: "2027-01-01T09:00",
    });
  });

  it("saving builds on the latest copy: an order that just ran is revived, untouched fields kept", () => {
    const latest = once("a", { enabled: false, completed_at: at(-0.01), prompt: "changed elsewhere" });
    expect(toSavePayload({ run_at_local: "2027-01-01T09:00" }, latest)).toMatchObject({
      enabled: true,
      run_at: "2027-01-01T09:00",
      prompt: "changed elsewhere",
    });
  });

  it("a new order can start on a project without looking edited", () => {
    const projects = [{ project_id: "p1", discord_channel_id: "c1" }] as Project[];
    const base = newOrderForm("p1", projects);
    expect(base).toMatchObject({ project_id: "p1", discord_channel_id: "c1" });
    expect(newOrderForm(null, projects)).toEqual(EMPTY_FORM);
    expect(isDirty(base, undefined, base)).toBe(false);
    expect(isDirty({ ...base, name: "x" }, undefined, base)).toBe(true);
  });

  it("picking a project fills or clears its thread but keeps a custom channel", () => {
    const projects = [{ project_id: "p1", discord_channel_id: "c1" }, { project_id: "p2" }] as Project[];
    const f = pickProject(EMPTY_FORM, "p1", projects);
    expect(f.project_id).toBe("p1");
    expect(f.discord_channel_id).toBe("c1");
    expect(pickProject(f, "p2", projects).discord_channel_id).toBe("");
    expect(pickProject({ ...f, discord_channel_id: "mine" }, "p2", projects).discord_channel_id).toBe("mine");
  });
});
