import CronInput from "@/components/CronInput";
import { inputCls, labelCls } from "@/components/tickets/shared";
import { pickProject } from "@/lib/orders";
import type { OrderForm } from "@/lib/orders";
import { minPacificLocal } from "@/lib/pacific";
import type { Project, PromptTemplate } from "@/lib/types";

interface Props {
  form: OrderForm;
  onChange: (next: OrderForm) => void;
  projects: Project[];
  prompts: PromptTemplate[];
  disabled: boolean;
}

export default function OrderFields({ form, onChange, projects, prompts, disabled }: Props) {
  const set = (patch: Partial<OrderForm>) => onChange({ ...form, ...patch });
  const selectable = projects.filter((p) => p.status !== "archived" || p.project_id === form.project_id);
  const unknownProject = form.project_id && !projects.some((p) => p.project_id === form.project_id);

  return (
    <fieldset disabled={disabled} className="space-y-4 min-w-0">
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <label className="block">
          <span className={labelCls}>Name</span>
          <input
            className={inputCls}
            value={form.name}
            onChange={(e) => set({ name: e.target.value })}
            placeholder="e.g. Daily health check"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Project</span>
          <select
            className={inputCls}
            value={form.project_id}
            onChange={(e) => onChange(pickProject(form, e.target.value, projects))}
          >
            <option value="">No project</option>
            {unknownProject && <option value={form.project_id}>Unknown project</option>}
            {selectable.map((p) => (
              <option key={p.project_id} value={p.project_id}>{p.name}</option>
            ))}
          </select>
        </label>
        <div>
          <span className={labelCls}>Schedule</span>
          <div className="flex gap-2 mb-2">
            {(["cron", "once"] as const).map((m) => (
              <button
                key={m}
                type="button"
                aria-pressed={form.mode === m}
                onClick={() => set({ mode: m })}
                className={`px-3 py-1 text-xs font-mono font-bold tracking-widest uppercase border transition-colors ${
                  form.mode === m
                    ? "bg-lcars-orange text-black border-lcars-orange"
                    : "border-lcars-border text-lcars-muted hover:text-lcars-text"
                }`}
              >
                {m === "cron" ? "Recurring" : "One-time"}
              </button>
            ))}
          </div>
          {form.mode === "cron" ? (
            <CronInput value={form.cron_expr} onChange={(cron_expr) => set({ cron_expr })} />
          ) : (
            <label className="block">
              <span className={labelCls}>Run at (Pacific time)</span>
              <input
                type="datetime-local"
                className={inputCls}
                min={minPacificLocal()}
                value={form.run_at_local}
                onChange={(e) => set({ run_at_local: e.target.value })}
              />
            </label>
          )}
        </div>
        <div className="space-y-4">
          <label className="block">
            <span className={labelCls}>Persona (optional)</span>
            <select
              className={inputCls}
              value={form.prompt_template_id}
              onChange={(e) => set({ prompt_template_id: e.target.value })}
            >
              <option value="">No persona</option>
              {prompts.map((p) => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className={labelCls}>Feature name (optional)</span>
            <input
              className={inputCls}
              value={form.feature_name}
              onChange={(e) => set({ feature_name: e.target.value })}
              placeholder="e.g. Bugs & Fixes"
            />
          </label>
          <label className="block">
            <span className={labelCls}>Discord channel ID (blank = main channel)</span>
            <input
              className={inputCls}
              value={form.discord_channel_id}
              onChange={(e) => set({ discord_channel_id: e.target.value })}
            />
          </label>
        </div>
      </div>
      <label className="block">
        <span className={labelCls}>Prompt</span>
        <textarea
          className={`${inputCls} resize-y`}
          rows={16}
          value={form.prompt}
          onChange={(e) => set({ prompt: e.target.value })}
          placeholder="The message to send to the Discord channel..."
        />
      </label>
    </fieldset>
  );
}
