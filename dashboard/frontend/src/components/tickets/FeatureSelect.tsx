import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { inputCls, labelCls } from "./shared";

interface Props {
  projectId: string;
  value: string;
  disabled?: boolean;
  onChange: (feature: string) => void;
}

/** Optional feature picker: the project's unfinished features, plus whatever is already set. */
export default function FeatureSelect({ projectId, value, disabled, onChange }: Props) {
  const features = useQuery({
    queryKey: ["features", projectId],
    queryFn: () => api.getFeatures({ project_id: projectId, page_size: "200" }),
    enabled: Boolean(projectId),
  });
  const names = (features.data?.items ?? []).filter((f) => f.status !== "completed").map((f) => f.name);
  const options = value && !names.includes(value) ? [value, ...names] : names;

  return (
    <label className="block">
      <span className={labelCls}>Feature</span>
      <select
        className={inputCls}
        value={value}
        disabled={disabled || !projectId}
        onChange={(e) => onChange(e.target.value)}
      >
        <option value="">No feature</option>
        {options.map((name) => (
          <option key={name} value={name}>{name}</option>
        ))}
      </select>
      {features.error && <span className="text-xs font-mono text-lcars-amber">Couldn't load features</span>}
    </label>
  );
}
