import type { ReactNode } from "react";
import type { FeatureGroup } from "@/lib/home";
import { errorDetail } from "@/lib/tickets";

export function Panel({ label, count, children }: { label: string; count?: number; children: ReactNode }) {
  return (
    <section className="bg-lcars-panel border border-lcars-border">
      <h2 className="px-3 py-1 border-b border-lcars-border text-lcars-orange text-xs font-mono tracking-[0.2em] uppercase">
        {label}
        {count ? ` (${count})` : ""}
      </h2>
      <div className="py-1">{children}</div>
    </section>
  );
}

export const Note = ({ children }: { children: ReactNode }) => (
  <div className="px-3 py-2 text-lcars-muted font-mono text-sm">{children}</div>
);

export const Loading = () => <Note>── RETRIEVING ──</Note>;

export const Failure = ({ error }: { error: unknown }) => (
  <div role="alert" className="px-3 py-2 text-lcars-red font-mono text-sm break-words">
    Couldn't load: {errorDetail(error)}
  </div>
);

/** One row: text on the left, a short state on the right; wraps on narrow screens. */
export const rowCls =
  "w-full flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-left px-3 py-2 pl-6 font-mono hover:bg-lcars-border/30 transition-colors";

export function Groups<T>({ groups, row }: { groups: FeatureGroup<T>[]; row: (r: T) => ReactNode }) {
  return (
    <>
      {groups.map((g) => (
        <div key={g.key}>
          <div className="px-3 pt-2 text-xs font-mono tracking-widest text-lcars-cyan uppercase break-words">
            {g.project} · {g.feature || "no feature"}
          </div>
          {g.rows.map(row)}
        </div>
      ))}
    </>
  );
}

export const countRows = <T,>(groups: FeatureGroup<T>[]) => groups.reduce((n, g) => n + g.rows.length, 0);
