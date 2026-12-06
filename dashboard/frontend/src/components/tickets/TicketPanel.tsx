import { useIsMutating, useMutation, useMutationState, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import StatusBadge from "@/components/StatusBadge";
import { api } from "@/lib/api";
import { formatPacific, minPacificLocal } from "@/lib/pacific";
import { ALL_STATUSES, canSchedule, errorDetail, sourceLabel, workMode } from "@/lib/tickets";
import type { Order, Ticket, TicketStatus } from "@/lib/types";
import { capitalize } from "@/lib/utils";
import FeatureSelect from "./FeatureSelect";
import { inputCls, labelCls, LinkedOrder, primaryBtn, secondaryBtn } from "./shared";

interface Props {
  ticket: Ticket;
  orders: Order[];
  projectName: string;
  archived: boolean;
  refreshError: string | null;
  onClose: () => void;
}

const sectionCls = "border-t border-lcars-border pt-3 space-y-2";
const headingCls = "text-lcars-orange text-xs font-mono tracking-[0.2em] uppercase";
// Ticket text can come from clients: render it only as React text nodes.
const plainCls = "text-sm font-mono text-lcars-text whitespace-pre-wrap break-words";

/** Mount with key={ticket.id} so the form fields reset when another ticket is opened. */
export default function TicketPanel({ ticket, orders, projectName, archived, refreshError, onClose }: Props) {
  const queryClient = useQueryClient();
  const [pickedStatus, setPickedStatus] = useState<TicketStatus | null>(null);
  const [note, setNote] = useState("");
  const [scheduling, setScheduling] = useState(false);
  const [runAt, setRunAt] = useState("");
  // A text selection dragged out of the panel ends in a click on the backdrop; don't close on that.
  const pressedBackdrop = useRef(false);

  // Keyed by ticket so busy and error state survive closing and reopening the panel.
  const mutationKey = ["ticket", ticket.id];
  const action = useMutation({
    mutationKey,
    mutationFn: (call: () => Promise<unknown>) => call(),
    // Returned so buttons stay disabled until the refetch lands.
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: ["tickets"] }),
        queryClient.invalidateQueries({ queryKey: ["orders"] }),
      ]),
  });
  const busy = useIsMutating({ mutationKey }) > 0;
  const errors = useMutationState({ filters: { mutationKey }, select: (m) => m.state.error });
  const actionError = errors[errors.length - 1];

  const status = pickedStatus ?? ticket.status;
  const mode = workMode(ticket, archived);
  const history = [...ticket.history].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));

  function setStatus() {
    const data = { status, note: note.trim() };
    action.mutate(() => api.updateTicket(ticket.id, data), {
      onSuccess: () => {
        setPickedStatus(null);
        setNote("");
      },
    });
  }

  function addNote() {
    const data = { note: note.trim() };
    action.mutate(() => api.updateTicket(ticket.id, data), { onSuccess: () => setNote("") });
  }

  function work(runAtValue?: string) {
    const force = mode === "rerun";
    if (force) {
      const what = runAtValue ? "Reschedule" : "Re-run";
      if (!window.confirm(`${what} this ticket? It is already in progress with a work order.`)) return;
    }
    const data = {
      ...(runAtValue ? { run_at: runAtValue } : {}),
      ...(force ? { force: true } : {}),
    };
    action.mutate(() => api.workTicket(ticket.id, data), {
      onSuccess: () => {
        setPickedStatus(null);
        setScheduling(false);
        setRunAt("");
      },
    });
  }

  return (
    <div
      className="fixed inset-0 z-[60] flex justify-end bg-black/60"
      onMouseDown={(e) => {
        pressedBackdrop.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        if (pressedBackdrop.current && e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-label="Ticket detail"
        className="w-full max-w-xl h-full overflow-y-auto bg-lcars-bg border-l border-lcars-border p-4 space-y-4"
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lcars-cyan font-mono text-sm font-bold break-words min-w-0">{ticket.title}</h2>
          <button className={secondaryBtn} onClick={onClose}>CLOSE</button>
        </div>

        <div className="text-xs font-mono text-lcars-muted space-y-1 break-words">
          <div className="flex items-center gap-2">
            <StatusBadge status={ticket.status} />
            <span>{projectName}</span>
          </div>
          <div>
            {sourceLabel(ticket)} · {ticket.reporter.name || ticket.reporter.phone || "unknown reporter"}
          </div>
          <div>
            Created {formatPacific(ticket.created_at)} · Updated {formatPacific(ticket.updated_at)}
          </div>
          <div>
            <LinkedOrder ticket={ticket} orders={orders} />
          </div>
        </div>

        {refreshError && (
          <div className="text-lcars-amber font-mono text-xs">Refresh failed: {refreshError}</div>
        )}

        <FeatureSelect
          projectId={ticket.project_id}
          value={ticket.feature_name ?? ""}
          disabled={busy}
          onChange={(feature_name) => action.mutate(() => api.updateTicket(ticket.id, { feature_name }))}
        />

        <div className={sectionCls}>
          <h3 className={headingCls}>Description</h3>
          <div className={plainCls}>{ticket.body}</div>
        </div>

        <div className={sectionCls}>
          <h3 className={headingCls}>Actions</h3>
          <label className="block">
            <span className={labelCls}>Status</span>
            <select
              className={inputCls}
              value={status}
              disabled={busy}
              onChange={(e) => {
                const next = e.target.value as TicketStatus;
                setPickedStatus(next === ticket.status ? null : next);
              }}
            >
              {ALL_STATUSES.map((s) => (
                <option key={s} value={s}>{capitalize(s)}</option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className={labelCls}>Note</span>
            <textarea
              className={inputCls}
              rows={3}
              value={note}
              disabled={busy}
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          <div className="flex flex-wrap gap-2">
            <button className={primaryBtn} disabled={busy || status === ticket.status} onClick={setStatus}>
              SET STATUS
            </button>
            <button className={secondaryBtn} disabled={busy || !note.trim()} onClick={addNote}>
              ADD NOTE
            </button>
          </div>
          {actionError && (
            <div role="alert" className="border border-lcars-red text-lcars-red font-mono text-sm p-2 break-words">
              {errorDetail(actionError)}
            </div>
          )}

          {mode !== "none" && (
            <div className="flex flex-wrap gap-2 pt-2">
              <button className={primaryBtn} disabled={busy} onClick={() => work()}>
                {mode === "rerun" ? "FORCE RE-RUN" : "WORK NOW"}
              </button>
              <button className={secondaryBtn} disabled={busy} onClick={() => setScheduling((v) => !v)}>
                {mode === "rerun" ? "RESCHEDULE" : "SCHEDULE WORK…"}
              </button>
            </div>
          )}
          {mode !== "none" && scheduling && (
            <div className="space-y-2">
              <label className="block">
                <span className={labelCls}>Run at (Pacific time)</span>
                <input
                  type="datetime-local"
                  className={inputCls}
                  min={minPacificLocal()}
                  value={runAt}
                  disabled={busy}
                  onChange={(e) => setRunAt(e.target.value)}
                />
              </label>
              <button className={primaryBtn} disabled={busy || !canSchedule(runAt)} onClick={() => work(runAt)}>
                SCHEDULE
              </button>
            </div>
          )}
          {archived && (
            <div className="text-xs font-mono text-lcars-muted">
              Project is archived: work actions are unavailable.
            </div>
          )}
        </div>

        <div className={sectionCls}>
          <h3 className={headingCls}>History</h3>
          {history.length === 0 && <div className="text-xs font-mono text-lcars-muted">No history</div>}
          {history.map((h, i) => (
            <div key={i}>
              <div className="text-xs font-mono text-lcars-muted">
                {formatPacific(h.at)} · {capitalize(h.kind)}
                {h.status ? ` · ${capitalize(h.status)}` : ""}
              </div>
              <div className={plainCls}>{h.text}</div>
            </div>
          ))}
        </div>

        {ticket.reply_drafts.length > 0 && (
          <div className={sectionCls}>
            <h3 className={headingCls}>Reply drafts (read-only)</h3>
            {ticket.reply_drafts.map((d) => (
              <div key={d.id}>
                <div className="flex items-center gap-2 text-xs font-mono text-lcars-muted">
                  <StatusBadge status={d.status} />
                  <span>{formatPacific(d.created_at)}</span>
                </div>
                <div className={plainCls}>{d.text}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
