import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { Order, PromptTemplate } from "../lib/types";
import CronInput from "../components/CronInput";
import cronstrue from "cronstrue";

const STATUS_COLORS: Record<string, string> = {
  dispatched: "text-lcars-green",
  failed: "text-lcars-red",
  skipped: "text-lcars-amber",
  unknown: "text-lcars-muted",
  missed: "text-lcars-red",
  superseded: "text-lcars-amber",
};

const PT = "America/Los_Angeles";

// Format a Date as "YYYY-MM-DDTHH:mm" wall-clock time in Pacific.
function toPacificLocal(d: Date): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: PT,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(d);
  const g = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return `${g("year")}-${g("month")}-${g("day")}T${g("hour")}:${g("minute")}`;
}

// Earliest allowed one-time run (now + 1 minute) as Pacific wall-clock, comparable as a string.
function minPacificLocal(): string {
  const nowPt = toPacificLocal(new Date());
  const asUtc = new Date(nowPt + ":00Z");
  return new Date(asUtc.getTime() + 60_000).toISOString().slice(0, 16);
}

function formatPacific(iso: string): string {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  const s = new Intl.DateTimeFormat("en-US", {
    timeZone: PT,
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(d);
  return `${s} PT`;
}

const isOnce = (o: Order) => !!o.run_at;
const needsNewTime = (o: Order) =>
  isOnce(o) && (!!o.completed_at || o.last_status === "missed" || o.last_status === "superseded");

const EMPTY_FORM = {
  name: "",
  project_id: "",
  prompt: "",
  prompt_template_id: "",
  discord_channel_id: "",
  cron_expr: "",
  mode: "cron" as "cron" | "once",
  run_at_local: "",
  enabled: true,
  feature_name: "",
};

function isCronValid(expr: string): boolean {
  if (!expr.trim()) return false;
  try {
    cronstrue.toString(expr);
    return true;
  } catch {
    return false;
  }
}

function safeDescribe(expr: string): string {
  try {
    return cronstrue.toString(expr, { use24HourTimeFormat: false });
  } catch {
    return "";
  }
}

export default function Orders() {
  const [orders, setOrders] = useState<Order[]>([]);
  const [prompts, setPrompts] = useState<PromptTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [expandedPrompts, setExpandedPrompts] = useState<Set<string>>(new Set());
  const togglePrompt = (id: string) =>
    setExpandedPrompts((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const [form, setForm] = useState({ ...EMPTY_FORM });
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingOrig, setEditingOrig] = useState<Order | null>(null);
  const [saving, setSaving] = useState(false);
  const [triggering, setTriggering] = useState<string | null>(null);

  useEffect(() => {
    load();
  }, []);

  async function load() {
    try {
      setLoading(true);
      setError(null);
      const [o, p] = await Promise.all([api.getOrders(), api.getPrompts()]);
      setOrders(o);
      setPrompts(p);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }

  function startEdit(s: Order) {
    setForm({
      name: s.name,
      project_id: s.project_id ?? "",
      prompt: s.prompt ?? "",
      prompt_template_id: s.prompt_template_id ?? "",
      discord_channel_id: s.discord_channel_id ?? "",
      cron_expr: s.cron_expr ?? "",
      mode: isOnce(s) ? "once" : "cron",
      run_at_local: s.run_at ? toPacificLocal(new Date(s.run_at)) : "",
      enabled: s.enabled,
      feature_name: s.feature_name ?? "",
    });
    setEditingId(s.id);
    setEditingOrig(s);
    setCreating(false);
  }

  function cancelForm() {
    setCreating(false);
    setEditingId(null);
    setEditingOrig(null);
    setForm({ ...EMPTY_FORM });
  }

  // Original run_at as Pacific wall-clock, if editing an existing one-off.
  const origLocal = editingOrig?.run_at ? toPacificLocal(new Date(editingOrig.run_at)) : null;
  const onceTimeChanged = form.run_at_local !== origLocal;

  function formValid(): boolean {
    if (!form.name || !form.prompt) return false;
    if (form.mode === "cron") return isCronValid(form.cron_expr);
    if (!form.run_at_local) return false;
    if (!editingId || onceTimeChanged) return form.run_at_local >= minPacificLocal();
    return true;
  }

  async function save() {
    setSaving(true);
    try {
      const { mode, run_at_local, ...rest } = form;
      let enabled = rest.enabled;
      let cron_expr = "";
      let run_at = "";
      if (mode === "cron") {
        cron_expr = rest.cron_expr;
      } else if (editingOrig?.run_at && !onceTimeChanged) {
        run_at = editingOrig.run_at; // unchanged: resend original ISO (UTC)
      } else {
        run_at = run_at_local; // naive string: backend treats it as Pacific
        if (editingOrig && needsNewTime(editingOrig)) enabled = true;
      }
      const payload = { ...rest, enabled, cron_expr, run_at };
      if (editingId) {
        await api.updateOrder(editingId, payload);
        setEditingId(null);
      } else {
        await api.createOrder(payload);
        setCreating(false);
      }
      setEditingOrig(null);
      setForm({ ...EMPTY_FORM });
      await load();
    } catch (e) {
      alert(String(e));
    } finally {
      setSaving(false);
    }
  }

  async function toggle(s: Order) {
    if (needsNewTime(s)) {
      startEdit(s); // re-enabling needs a new future run time
      return;
    }
    try {
      await api.updateOrder(s.id, { enabled: !s.enabled });
      await load();
    } catch (e) {
      alert(String(e));
    }
  }

  async function trigger(s: Order) {
    setTriggering(s.id);
    try {
      const result = await api.triggerOrder(s.id);
      alert(`Dispatched: ${result.status}`);
      await load();
    } catch (e) {
      alert(String(e));
    } finally {
      setTriggering(null);
    }
  }

  async function remove(s: Order) {
    if (!confirm(`Delete order "${s.name}"?`)) return;
    try {
      await api.deleteOrder(s.id);
      await load();
    } catch (e) {
      alert(String(e));
    }
  }

  const promptName = (id: string) => prompts.find((p) => p.id === id)?.name ?? id;

  const inputCls = "w-full bg-lcars-panel border border-lcars-border text-lcars-text font-mono text-sm px-3 py-2 focus:outline-none focus:border-lcars-orange placeholder:text-lcars-muted";
  const labelCls = "block text-xs font-mono tracking-widest text-lcars-muted uppercase mb-1";

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-1 h-6 bg-lcars-orange" />
          <h1 className="text-lcars-orange font-mono text-xs tracking-[0.3em] uppercase">
            Standing Orders
          </h1>
        </div>
        {!creating && !editingId && (
          <button
            onClick={() => setCreating(true)}
            className="px-4 py-1.5 text-xs font-mono font-bold tracking-widest uppercase bg-lcars-orange text-black hover:bg-lcars-amber transition-colors"
          >
            + New Order
          </button>
        )}
      </div>

      {(creating || editingId) && (
        <div className="bg-lcars-panel border border-lcars-border">
          <div className="px-3 py-1 border-b border-lcars-border">
            <span className="text-lcars-orange text-xs font-mono tracking-[0.2em] uppercase">
              {editingId ? "Edit Order" : "New Order"}
            </span>
          </div>
          <div className="p-4 space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label className={labelCls}>Name</label>
                <input
                  className={inputCls}
                  value={form.name}
                  onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                  placeholder="e.g. Daily health check"
                />
              </div>
              <div>
                <label className={labelCls}>Schedule</label>
                <div className="flex gap-2 mb-2">
                  {(["cron", "once"] as const).map((m) => (
                    <button
                      key={m}
                      type="button"
                      onClick={() => setForm((f) => ({ ...f, mode: m }))}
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
                  <CronInput
                    value={form.cron_expr}
                    onChange={(v) => setForm((f) => ({ ...f, cron_expr: v }))}
                  />
                ) : (
                  <div>
                    <label className={labelCls}>Run at (Pacific time)</label>
                    <input
                      type="datetime-local"
                      className={inputCls}
                      value={form.run_at_local}
                      onChange={(e) => setForm((f) => ({ ...f, run_at_local: e.target.value }))}
                    />
                  </div>
                )}
              </div>
              <div>
                <label className={labelCls}>Persona (optional)</label>
                <select
                  className={inputCls}
                  value={form.prompt_template_id}
                  onChange={(e) => setForm((f) => ({ ...f, prompt_template_id: e.target.value }))}
                >
                  <option value="">No persona</option>
                  {prompts.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className={labelCls}>Discord Channel ID (optional — defaults to main channel)</label>
                <input
                  className={inputCls}
                  value={form.discord_channel_id}
                  onChange={(e) => setForm((f) => ({ ...f, discord_channel_id: e.target.value }))}
                  placeholder="Leave blank to use default channel"
                />
              </div>
              <div>
                <label className={labelCls}>Feature Name (optional)</label>
                <input
                  className={inputCls}
                  value={form.feature_name}
                  onChange={(e) => setForm((f) => ({ ...f, feature_name: e.target.value }))}
                  placeholder="e.g. Bugs & Fixes"
                />
              </div>
            </div>
            <div>
              <label className={labelCls}>Prompt</label>
              <textarea
                className={inputCls}
                rows={4}
                value={form.prompt}
                onChange={(e) => setForm((f) => ({ ...f, prompt: e.target.value }))}
                placeholder="The message to send to the Discord channel..."
              />
            </div>
            <div className="flex gap-3">
              <button
                onClick={save}
                disabled={saving || !formValid()}
                className="px-4 py-1.5 text-xs font-mono font-bold tracking-widest uppercase bg-lcars-orange text-black hover:bg-lcars-amber disabled:opacity-40 transition-colors"
              >
                {saving ? "SAVING..." : "SAVE"}
              </button>
              <button
                onClick={cancelForm}
                className="px-4 py-1.5 text-xs font-mono font-bold tracking-widest uppercase border border-lcars-border text-lcars-muted hover:text-lcars-text hover:border-lcars-muted transition-colors"
              >
                CANCEL
              </button>
            </div>
          </div>
        </div>
      )}

      {loading && (
        <div className="text-lcars-muted font-mono text-sm animate-pulse p-4">── RETRIEVING ──</div>
      )}
      {error && <div className="text-lcars-red font-mono text-sm p-4">{error}</div>}

      {!loading && orders.length === 0 && !creating && (
        <div className="text-lcars-muted font-mono text-sm p-4">NO ORDERS ON RECORD</div>
      )}

      <div className="space-y-3">
        {orders.map((s) => (
          <div
            key={s.id}
            className={`bg-lcars-panel border border-lcars-border ${!s.enabled ? "opacity-50" : ""}`}
          >
            <div className="px-3 py-1 border-b border-lcars-border flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1">
              <div className="flex items-center gap-3">
                <span className="text-lcars-cyan font-mono text-xs font-bold tracking-widest uppercase">{s.name}</span>
                {isOnce(s) && (
                  <span className="text-xs font-mono font-bold tracking-widest text-lcars-cyan">ONE-TIME</span>
                )}
                {(() => {
                  const [label, cls] = isOnce(s) && s.completed_at
                    ? ["DONE", "text-lcars-green"]
                    : isOnce(s) && s.last_status === "missed"
                    ? ["MISSED", "text-lcars-red"]
                    : isOnce(s) && s.last_status === "superseded"
                    ? ["SUPERSEDED", "text-lcars-amber"]
                    : s.enabled
                    ? ["ENABLED", "text-lcars-green"]
                    : ["DISABLED", "text-lcars-muted"];
                  return <span className={`text-xs font-mono font-bold tracking-widest ${cls}`}>{label}</span>;
                })()}
              </div>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => trigger(s)}
                  disabled={triggering === s.id}
                  className="text-xs font-mono bg-lcars-blue/20 border border-lcars-blue text-lcars-cyan px-3 py-1 hover:bg-lcars-blue/30 disabled:opacity-50 transition-colors"
                >
                  {triggering === s.id ? "TRIGGERING..." : "TRIGGER NOW"}
                </button>
                <button
                  onClick={() => startEdit(s)}
                  className="text-xs font-mono text-lcars-muted hover:text-lcars-text tracking-widest transition-colors"
                >
                  EDIT
                </button>
                <button
                  onClick={() => toggle(s)}
                  className="text-xs font-mono text-lcars-muted hover:text-lcars-text tracking-widest transition-colors"
                >
                  {s.enabled ? "DISABLE" : "ENABLE"}
                </button>
                <button
                  onClick={() => remove(s)}
                  className="text-xs font-mono text-lcars-border hover:text-lcars-red tracking-widest transition-colors"
                >
                  DELETE
                </button>
              </div>
            </div>
            <div className="p-4">
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-4 text-xs font-mono">
                <div>
                  {isOnce(s) ? (
                    <>
                      <span className="text-lcars-muted tracking-widest">RUN AT</span>
                      <div className="text-lcars-amber mt-0.5">{formatPacific(s.run_at!)}</div>
                    </>
                  ) : (
                    <>
                      <span className="text-lcars-muted tracking-widest">CRON</span>
                      <div className="text-lcars-amber mt-0.5">{s.cron_expr}</div>
                      {safeDescribe(s.cron_expr) && (
                        <div className="text-lcars-muted text-[10px] mt-0.5">{safeDescribe(s.cron_expr)}</div>
                      )}
                    </>
                  )}
                </div>
                <div>
                  <span className="text-lcars-muted tracking-widest">PERSONA</span>
                  <div className="text-lcars-text mt-0.5">{s.prompt_template_id ? promptName(s.prompt_template_id) : "—"}</div>
                </div>
                <div>
                  <span className="text-lcars-muted tracking-widest">CHANNEL</span>
                  <div className="text-lcars-text mt-0.5">{s.discord_channel_id || "default"}</div>
                </div>
                <div>
                  <span className="text-lcars-muted tracking-widest">FEATURE</span>
                  <div className="text-lcars-text mt-0.5">{s.feature_name || "—"}</div>
                </div>
              </div>
              {s.prompt && (
                <div className="mt-3 text-xs font-mono">
                  <span className="text-lcars-muted tracking-widest">PROMPT</span>
                  <div
                    className={`text-lcars-text mt-0.5 whitespace-pre-wrap ${
                      expandedPrompts.has(s.id) ? "" : "line-clamp-3"
                    }`}
                  >
                    {s.prompt}
                  </div>
                  {(s.prompt.length > 180 || s.prompt.split("\n").length > 3) && (
                    <button
                      type="button"
                      onClick={() => togglePrompt(s.id)}
                      className="mt-1 text-lcars-muted hover:text-lcars-text tracking-widest"
                    >
                      {expandedPrompts.has(s.id) ? "▲ COLLAPSE" : "▼ EXPAND"}
                    </button>
                  )}
                </div>
              )}
              <div className="mt-2 text-xs font-mono text-lcars-muted">
                LAST RUN:{" "}
                <span className="text-lcars-text">
                  {s.last_run ? new Date(s.last_run).toLocaleString().toUpperCase() : "NEVER"}
                </span>
                {" — "}
                <span className={STATUS_COLORS[s.last_status] ?? "text-lcars-muted"}>
                  {s.last_status.toUpperCase()}
                </span>
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
