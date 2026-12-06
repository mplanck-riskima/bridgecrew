/** TypeScript interfaces mirroring backend models. */

export interface Feature {
  feature_id: string;
  project_id: string;
  name: string;
  description: string;
  status: "active" | "completed" | "abandoned";
  session_id: string;
  prompt_template_id: string;
  subdir: string;
  total_cost_usd: number;
  total_input_tokens: number;
  total_output_tokens: number;
  summary: string | null;
  git_branch: string | null;
  markdown_content: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface FeatureCostBreakdown {
  by_model: Record<string, {
    cost_usd: number;
    input_tokens: number;
    output_tokens: number;
  }>;
}

export interface PromptTemplate {
  id: string;
  name: string;
  description: string;
  content: string;
  updated_at: string;
}

export interface Order {
  id: string;
  name: string;
  project_id: string;
  prompt: string;
  prompt_template_id: string;
  discord_channel_id: string | null;
  cron_expr: string;
  run_at?: string | null;
  completed_at?: string | null;
  next_run_at?: string | null;
  enabled: boolean;
  feature_name?: string;
  last_run: string | null;
  last_status: "dispatched" | "failed" | "skipped" | "unknown" | "missed" | "superseded";
}

export interface ProjectMaintainer {
  id: string;
  project_id: string;
  name: string;
  cron_expr: string;
  enabled: boolean;
  log_sources: string;
  detection_instructions: string;
  fix_instructions: string;
  log_ttl_days: number;
  last_run: string | null;
  last_status: "dispatched" | "failed" | "skipped" | "unknown";
  created_at: string;
}

export type TicketStatus =
  | "backlog"
  | "new"
  | "triaged"
  | "in_progress"
  | "waiting_owner"
  | "resolved"
  | "closed";

export interface Ticket {
  id: string;
  project_id: string;
  title: string;
  body: string;
  status: TicketStatus;
  reporter: { name: string; phone: string };
  source_type: "group" | "dm" | "discord" | "external";
  source_id?: string;
  feature_name?: string;
  last_dispatched_at?: string | null;
  created_by?: string;
  related_order_id?: string | null;
  history: { at: string; kind: string; text: string; status?: TicketStatus | null }[];
  reply_drafts: {
    id: string;
    text: string;
    status: "pending" | "approved" | "rejected" | "sending" | "send_unknown" | "sent";
    created_at: string;
  }[];
  created_at: string;
  updated_at: string;
}

export interface Project {
  project_id: string;
  name: string;
  description: string;
  status: string;
  prompt_template_id: string | null;
  default_feature_name: string | null;
  discord_channel_id?: string;
  created_at: string;
  updated_at: string;
  features?: Feature[];
  total_cost_usd?: number;
  feature_count?: number;
}

export interface CostBreakdown {
  total_usd: number;
  by_agent: Record<string, number>;
  by_project: Record<string, number>;
  by_model: Record<string, number>;
  by_category: Record<string, number>;
}

export interface CostTimelineEntry {
  date: string;
  total: number;
  count: number;
}

export interface ActivityEntry {
  activity_id: string;
  project_id: string;
  role: "user" | "assistant";
  author: string;
  content: string;
  feature_name: string | null;
  created_at: string;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface Task {
  task_id: string;
  title: string;
  status: string;
  description?: string;
  assigned_to?: string;
  cost_usd: number;
  created_at: string;
  pr_url?: string;
  last_output?: string;
  feature_title?: string;
}

export interface AgentSummary {
  persona_name: string;
  status: string;
  model: string;
  total_cost_usd: number;
  enabled: boolean;
  active_tasks: Task[];
}

export interface PersonaDefinition {
  persona_name: string;
  system_prompt: string;
  model: string;
  allowed_tools: string[];
  max_budget_usd: number;
  enabled: boolean;
}
