import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { formatPacific, minPacificLocal, toPacificLocal } from "./pacific";
import {
  ALL_STATUSES,
  canSchedule,
  errorDetail,
  filterTickets,
  groupByProject,
  sourceLabel,
  workMode,
} from "./tickets";
import type { Project, Ticket } from "./types";

function ticket(over: Partial<Ticket> = {}): Ticket {
  return {
    id: "t1",
    project_id: "p1",
    title: "Title",
    body: "Body",
    status: "new",
    reporter: { name: "Ann", phone: "" },
    source_type: "discord",
    related_order_id: null,
    history: [],
    reply_drafts: [],
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

function project(over: Partial<Project> = {}): Project {
  return {
    project_id: "p1",
    name: "One",
    description: "",
    status: "active",
    prompt_template_id: null,
    default_feature_name: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("ALL_STATUSES", () => {
  it("lists every backend status", () => {
    expect(ALL_STATUSES).toEqual([
      "backlog",
      "new",
      "triaged",
      "in_progress",
      "waiting_owner",
      "resolved",
      "closed",
    ]);
  });
});

describe("filterTickets", () => {
  const all = ALL_STATUSES.map((status) => ticket({ id: status, status }));

  it("open excludes resolved and closed", () => {
    expect(filterTickets(all, "open").map((t) => t.id)).toEqual([
      "backlog",
      "new",
      "triaged",
      "in_progress",
      "waiting_owner",
    ]);
  });

  it("a status keeps only that status", () => {
    expect(filterTickets(all, "closed").map((t) => t.id)).toEqual(["closed"]);
  });
});

describe("groupByProject", () => {
  const projects = [
    project(),
    project({ project_id: "p2", name: "Two", status: "archived" }),
    project({ project_id: "p3", name: "Empty" }),
  ];

  it("sorts groups and tickets newest first, with counts and archived flag", () => {
    const groups = groupByProject(
      [
        ticket({ id: "a", updated_at: "2026-01-02T00:00:00Z" }),
        ticket({ id: "b", project_id: "p2", status: "closed", updated_at: "2026-01-04T00:00:00Z" }),
        // Fractional seconds must compare by time, not by string.
        ticket({ id: "c", updated_at: "2026-01-02T00:00:00.500000Z" }),
        ticket({ id: "d", status: "backlog", updated_at: "2026-01-01T00:00:00Z" }),
      ],
      projects,
    );
    expect(groups.map((g) => [g.projectId, g.name, g.archived])).toEqual([
      ["p2", "Two", true],
      ["p1", "One", false],
    ]);
    expect(groups[1]?.tickets.map((t) => t.id)).toEqual(["c", "a", "d"]);
    expect(groups[1]?.counts).toEqual({ new: 2, backlog: 1 });
    expect(groups[0]?.counts).toEqual({ closed: 1 });
  });

  it("merges unknown and empty project ids into Unknown project", () => {
    const groups = groupByProject(
      [ticket({ id: "a", project_id: "nope" }), ticket({ id: "b", project_id: "" })],
      projects,
    );
    expect(groups).toHaveLength(1);
    expect(groups[0]).toMatchObject({ projectId: "", name: "Unknown project", archived: false });
    expect(groups[0]?.tickets).toHaveLength(2);
  });

  it("does not reorder the input array", () => {
    const input = [
      ticket({ id: "old" }),
      ticket({ id: "new", updated_at: "2026-02-01T00:00:00Z" }),
    ];
    groupByProject(input, projects);
    expect(input.map((t) => t.id)).toEqual(["old", "new"]);
  });
});

describe("sourceLabel", () => {
  it("labels each source", () => {
    expect(sourceLabel(ticket({ source_type: "group" }))).toBe("WhatsApp group");
    expect(sourceLabel(ticket({ source_type: "dm" }))).toBe("WhatsApp DM");
    expect(sourceLabel(ticket({ created_by: "Ann" }))).toBe("Discord");
    expect(sourceLabel(ticket({ created_by: "dashboard" }))).toBe("Dashboard");
  });
});

describe("workMode", () => {
  it("is none for archived, resolved or closed", () => {
    expect(workMode(ticket(), true)).toBe("none");
    expect(workMode(ticket({ status: "resolved" }), false)).toBe("none");
    expect(workMode(ticket({ status: "closed" }), false)).toBe("none");
  });

  it("is none without a project", () => {
    expect(workMode(ticket({ project_id: "" }), false)).toBe("none");
    expect(workMode(ticket({ project_id: "", status: "in_progress", related_order_id: "o1" }), false)).toBe("none");
  });

  it("is rerun only when in progress with an order", () => {
    expect(workMode(ticket({ status: "in_progress", related_order_id: "o1" }), false)).toBe("rerun");
    expect(workMode(ticket({ status: "in_progress" }), false)).toBe("work");
    expect(workMode(ticket({ status: "triaged", related_order_id: "o1" }), false)).toBe("work");
  });
});

describe("errorDetail", () => {
  it("returns the JSON detail string", () => {
    expect(errorDetail(new Error('409: {"detail":"busy"}'))).toBe("busy");
  });

  it("falls through to the message otherwise", () => {
    expect(errorDetail(new Error("500: Internal Server Error"))).toBe("500: Internal Server Error");
    expect(errorDetail(new Error('422: {"detail":[{"msg":"x"}]}'))).toBe('422: {"detail":[{"msg":"x"}]}');
    expect(errorDetail(new Error("502: null"))).toBe("502: null");
    expect(errorDetail("boom")).toBe("boom");
  });
});

describe("pacific time", () => {
  it("formats wall-clock Pacific across DST", () => {
    expect(toPacificLocal(new Date("2026-01-15T20:05:00Z"))).toBe("2026-01-15T12:05");
    expect(toPacificLocal(new Date("2026-07-15T07:00:00Z"))).toBe("2026-07-15T00:00");
    expect(formatPacific("2026-01-15T20:05:00Z")).toBe("Jan 15, 2026, 12:05 PM PT");
    expect(formatPacific("not a date")).toBe("not a date");
  });

  it("minPacificLocal is one minute from now in Pacific", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-15T20:05:00Z"));
    expect(minPacificLocal()).toBe("2026-01-15T12:06");
  });
});

describe("canSchedule", () => {
  it("rejects empty and past values", () => {
    expect(canSchedule("")).toBe(false);
    expect(canSchedule("2000-01-01T00:00")).toBe(false);
  });

  it("accepts the minimum and later", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-15T20:05:00Z"));
    expect(canSchedule("2026-01-15T12:05")).toBe(false);
    expect(canSchedule("2026-01-15T12:06")).toBe(true);
  });
});

describe("api ticket calls", () => {
  function stubFetch() {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("[]"));
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("sessionStorage", { getItem: () => null, removeItem: () => {} });
    return () => {
      const [url, init] = fetch.mock.lastCall!;
      return [init?.method ?? "GET", url, init?.body ? JSON.parse(String(init.body)) : undefined];
    };
  }

  it("getTickets, optionally by project", async () => {
    const last = stubFetch();
    await api.getTickets();
    expect(last()).toEqual(["GET", "/api/tickets", undefined]);
    await api.getTickets("a&b");
    expect(last()).toEqual(["GET", "/api/tickets?project_id=a%26b", undefined]);
  });

  it("updateTicket", async () => {
    const last = stubFetch();
    await api.updateTicket("t1", { status: "closed", note: "done" });
    expect(last()).toEqual(["PATCH", "/api/tickets/t1", { status: "closed", note: "done" }]);
  });

  it("workTicket", async () => {
    const last = stubFetch();
    await api.workTicket("t1", { run_at: "2026-01-15T12:06", force: true });
    expect(last()).toEqual(["POST", "/api/tickets/t1/work", { run_at: "2026-01-15T12:06", force: true }]);
  });

  it("createTicket", async () => {
    const last = stubFetch();
    const data = { project_id: "p1", title: "T", description: "D", reporter_name: "dashboard" };
    await api.createTicket(data);
    expect(last()).toEqual(["POST", "/api/tickets", data]);
  });

  it("getAllProjects includes archived", async () => {
    const last = stubFetch();
    await api.getAllProjects();
    expect(last()).toEqual(["GET", "/api/projects?include_archived=true", undefined]);
  });
});

describe("external tickets", () => {
  it("are labelled with the calling system", () => {
    expect(sourceLabel(ticket({ source_type: "external", source_id: "monitor" }))).toBe("External: monitor");
  });
});
