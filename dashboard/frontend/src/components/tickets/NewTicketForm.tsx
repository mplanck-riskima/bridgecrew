import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/lib/api";
import { errorDetail } from "@/lib/tickets";
import type { Project } from "@/lib/types";
import FeatureSelect from "./FeatureSelect";
import { inputCls, labelCls, primaryBtn, secondaryBtn } from "./shared";

interface Props {
  /** Projects a ticket may be filed against (archived ones already removed). */
  projects: Project[];
  initialProjectId?: string;
  onClose: () => void;
}

export default function NewTicketForm({ projects, initialProjectId, onClose }: Props) {
  const queryClient = useQueryClient();
  const [projectId, setProjectId] = useState(initialProjectId ?? "");
  const [title, setTitle] = useState("");
  const [feature, setFeature] = useState("");
  const [description, setDescription] = useState("");

  const create = useMutation({
    mutationFn: () =>
      api.createTicket({
        project_id: projectId,
        title: title.trim(),
        description: description.trim(),
        reporter_name: "dashboard",
        ...(feature ? { feature_name: feature } : {}),
      }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["tickets"] }),
  });

  return (
    <form
      className="bg-lcars-panel border border-lcars-border"
      onSubmit={(e) => {
        e.preventDefault();
        if (!create.isPending) create.mutate(undefined, { onSuccess: onClose });
      }}
    >
      <div className="px-3 py-1 border-b border-lcars-border">
        <span className="text-lcars-orange text-xs font-mono tracking-[0.2em] uppercase">New Ticket</span>
      </div>
      <div className="p-4 space-y-4">
        <label className="block">
          <span className={labelCls}>Project</span>
          <select className={inputCls} value={projectId} onChange={(e) => {
            setProjectId(e.target.value);
            setFeature("");
          }}>
            <option value="">Select a project</option>
            {projects.map((p) => (
              <option key={p.project_id} value={p.project_id}>{p.name}</option>
            ))}
          </select>
        </label>
        <FeatureSelect projectId={projectId} value={feature} onChange={setFeature} />
        <label className="block">
          <span className={labelCls}>Title</span>
          <input
            className={inputCls}
            maxLength={120}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <label className="block">
          <span className={labelCls}>Description</span>
          <textarea
            className={inputCls}
            rows={4}
            maxLength={4000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        {create.error && (
          <div className="text-lcars-red font-mono text-sm break-words">{errorDetail(create.error)}</div>
        )}
        <div className="flex gap-3">
          <button
            type="submit"
            className={primaryBtn}
            disabled={create.isPending || !projectId || !title.trim()}
          >
            {create.isPending ? "FILING..." : "FILE TICKET"}
          </button>
          <button type="button" className={secondaryBtn} disabled={create.isPending} onClick={onClose}>
            CANCEL
          </button>
        </div>
      </div>
    </form>
  );
}
