/** Typed fetch wrapper for the dashboard API. */

import type {
  ActivityEntry,
  AgentSummary,
  CostBreakdown,
  CostTimelineEntry,
  Feature,
  FeatureCostBreakdown,
  Order,
  PaginatedResponse,
  PersonaDefinition,
  Project,
  ProjectMaintainer,
  PromptTemplate,
  Ticket,
  TicketStatus,
} from "./types";
import { TOKEN_KEY } from "@/context/AuthContext";

const BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = sessionStorage.getItem(TOKEN_KEY);
  const baseHeaders: Record<string, string> = { "Content-Type": "application/json" };
  if (token) baseHeaders["Authorization"] = `Bearer ${token}`;

  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { ...baseHeaders, ...(init?.headers as Record<string, string> | undefined) },
  });

  if (res.status === 401) {
    sessionStorage.removeItem(TOKEN_KEY);
    window.location.href = "/login";
    throw new Error("401: Unauthorized");
  }
  if (!res.ok) {
    const body = await res.text();
    throw new Error(`${res.status}: ${body}`);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const api = {
  // Features
  getFeatures: (params?: Record<string, string>) => {
    const qs = params ? "?" + new URLSearchParams(params).toString() : "";
    return request<PaginatedResponse<Feature>>(`/features${qs}`);
  },
  getFeature: (id: string) => request<Feature>(`/features/${id}`),
  deleteFeature: (id: string) =>
    request<void>(`/features/${id}`, { method: "DELETE" }),
  getFeatureCostBreakdown: (featureId: string) =>
    request<FeatureCostBreakdown>(`/features/${encodeURIComponent(featureId)}/costs/breakdown`),

  // Prompt templates
  getPrompts: () => request<PromptTemplate[]>("/prompts"),
  createPrompt: (data: { name: string; description?: string; content: string }) =>
    request<PromptTemplate>("/prompts", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  updatePrompt: (id: string, data: Partial<PromptTemplate>) =>
    request<PromptTemplate>(`/prompts/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  deletePrompt: (id: string) =>
    request<void>(`/prompts/${id}`, { method: "DELETE" }),

  // Orders
  getOrders: () => request<Order[]>("/orders"),
  createOrder: (data: Omit<Order, "id" | "last_run" | "last_status">) =>
    request<Order>("/orders", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  updateOrder: (id: string, data: Partial<Order>) =>
    request<Order>(`/orders/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  deleteOrder: (id: string) =>
    request<void>(`/orders/${id}`, { method: "DELETE" }),
  triggerOrder: (id: string) =>
    request<{ status: string; channel_id: string }>(`/orders/${id}/trigger`, {
      method: "POST",
    }),

  // Tickets
  getTickets: (projectId?: string) => {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    return request<Ticket[]>(`/tickets${qs}`);
  },
  updateTicket: (id: string, data: { status?: TicketStatus; note?: string; feature_name?: string }) =>
    request<Ticket>(`/tickets/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  workTicket: (id: string, data: { run_at?: string; force?: boolean }) =>
    request<{ order_id: string; scheduled_for: string | null; ticket: Ticket }>(
      `/tickets/${encodeURIComponent(id)}/work`,
      { method: "POST", body: JSON.stringify(data) },
    ),
  createTicket: (data: {
    project_id: string;
    title: string;
    description: string;
    reporter_name: string;
    feature_name?: string;
  }) =>
    request<Ticket>("/tickets", {
      method: "POST",
      body: JSON.stringify(data),
    }),

  // Maintainers
  getMaintainers: (projectId: string) =>
    request<ProjectMaintainer[]>(`/maintainers?project_id=${encodeURIComponent(projectId)}`),
  createMaintainer: (data: Omit<ProjectMaintainer, "id" | "last_run" | "last_status" | "created_at">) =>
    request<ProjectMaintainer>("/maintainers", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  updateMaintainer: (id: string, data: Partial<ProjectMaintainer>) =>
    request<ProjectMaintainer>(`/maintainers/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  deleteMaintainer: (id: string) =>
    request<void>(`/maintainers/${id}`, { method: "DELETE" }),
  triggerMaintainer: (id: string) =>
    request<{ status: string }>(`/maintainers/${id}/trigger`, { method: "POST" }),

  // Costs
  getCostBreakdown: () => request<CostBreakdown>("/costs/breakdown"),
  getCostTimeline: (days = 30) =>
    request<CostTimelineEntry[]>(`/costs/timeline?days=${days}`),
  getCostsByAgent: (agent?: string) => {
    const qs = agent ? `?agent=${agent}` : "";
    return request<Record<string, unknown>[]>(`/costs/by-agent${qs}`);
  },

  // Activity feed
  getProjectActivity: (projectId: string, limit = 50) =>
    request<ActivityEntry[]>(`/projects/${projectId}/activity?limit=${limit}`),

  // Agents
  getAgents: () => request<AgentSummary[]>("/agents"),
  getAgentActivity: (agentName: string, limit = 30) =>
    request<ActivityEntry[]>(`/agents/${encodeURIComponent(agentName)}/activity?limit=${limit}`),

  // Personas
  getPersonas: () => request<PersonaDefinition[]>("/personas"),
  updatePersona: (name: string, data: Partial<PersonaDefinition>) =>
    request<PersonaDefinition>(`/personas/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  resetPersona: (name: string) =>
    request<PersonaDefinition>(`/personas/${encodeURIComponent(name)}/reset`, {
      method: "POST",
    }),

  // Memory
  getShortTermMemories: (params?: Record<string, string>) => {
    const qs = params ? "?" + new URLSearchParams(params).toString() : "";
    return request<PaginatedResponse<Record<string, unknown>>>(`/memory/short-term${qs}`);
  },
  getLongTermMemories: (params?: Record<string, string>) => {
    const qs = params ? "?" + new URLSearchParams(params).toString() : "";
    return request<PaginatedResponse<Record<string, unknown>>>(`/memory/long-term${qs}`);
  },
  searchMemories: (query: string) =>
    request<PaginatedResponse<Record<string, unknown>>>(
      `/memory/search?q=${encodeURIComponent(query)}`,
    ),

  // Projects
  getProjects: () => request<Project[]>("/projects"),
  getAllProjects: () => request<Project[]>("/projects?include_archived=true"),
  getProject: (id: string) => request<Project>(`/projects/${id}`),
  createProject: (data: { name: string; description?: string }) =>
    request<Project>("/projects", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  updateProject: (id: string, data: Partial<Project>) =>
    request<Project>(`/projects/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  deleteProject: (id: string) =>
    request<void>(`/projects/${id}`, { method: "DELETE" }),
};
