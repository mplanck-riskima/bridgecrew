/** Pacific (America/Los_Angeles) wall-clock helpers. */

const PT = "America/Los_Angeles";

// Format a Date as "YYYY-MM-DDTHH:mm" wall-clock time in Pacific.
export function toPacificLocal(d: Date): string {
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
export function minPacificLocal(): string {
  const nowPt = toPacificLocal(new Date());
  const asUtc = new Date(nowPt + ":00Z");
  return new Date(asUtc.getTime() + 60_000).toISOString().slice(0, 16);
}

export function formatPacific(iso: string): string {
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
