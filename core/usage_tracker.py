"""Scans ~/.claude/projects/**/*.jsonl to compute daily and weekly token usage."""
import json
import logging
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# Anthropic pricing per million tokens (Claude 5 family defaults)
_PRICING: dict[str, dict[str, float]] = {
    "fable": {
        "input": 8.0,
        "cache_read": 0.20,
        "cache_write": 10.0,
        "output": 40.0,
    },
    "opus": {
        "input": 4.0,
        "cache_read": 0.20,
        "cache_write": 5.0,
        "output": 20.0,
    },
    "sonnet": {
        "input": 2.0,
        "cache_read": 0.10,
        "cache_write": 2.50,
        "output": 10.0,
    },
    "haiku": {
        "input": 0.10,
        "cache_read": 0.01,
        "cache_write": 0.125,
        "output": 0.50,
    },
}


def _model_tier(model_name: str) -> str:
    if "fable" in model_name or "mythos" in model_name:
        return "fable"
    if "opus" in model_name:
        return "opus"
    if "haiku" in model_name:
        return "haiku"
    return "sonnet"


def _estimate_cost(model_name: str, input_tokens: int, cache_read: int, cache_write: int, output_tokens: int) -> float:
    tier = _model_tier(model_name)
    p = _PRICING[tier]
    m = 1_000_000
    return (
        input_tokens * p["input"] / m
        + cache_read * p["cache_read"] / m
        + cache_write * p["cache_write"] / m
        + output_tokens * p["output"] / m
    )


@dataclass
class UsagePeriod:
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    request_count: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens + self.output_tokens


@dataclass
class UsageSummary:
    five_hour: UsagePeriod = field(default_factory=UsagePeriod)
    today: UsagePeriod = field(default_factory=UsagePeriod)
    seven_day: UsagePeriod = field(default_factory=UsagePeriod)
    this_week: UsagePeriod = field(default_factory=UsagePeriod)
    daily_resets_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    weekly_resets_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def _next_midnight_utc(now: datetime) -> datetime:
    """Returns the next midnight UTC."""
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _next_monday_utc(now: datetime) -> datetime:
    """Returns next Monday midnight UTC."""
    days_until_monday = (7 - now.weekday()) % 7 or 7
    return (now + timedelta(days=days_until_monday)).replace(hour=0, minute=0, second=0, microsecond=0)


def get_usage_summary(claude_dir: Path | None = None) -> UsageSummary:
    """Scan all Claude session JSONL files and return a UsageSummary.

    Deduplicates by requestId, keeping only the final assistant turn per request
    (entries with stop_reason set, i.e. not None) to avoid double-counting
    streaming intermediate payloads.
    """
    if claude_dir is None:
        claude_dir = Path.home() / ".claude" / "projects"

    now = datetime.now(timezone.utc)
    five_hour_cutoff = now - timedelta(hours=5)
    seven_day_cutoff = now - timedelta(days=7)
    today_cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)
    # Weekly: start of current week (Monday)
    week_cutoff = today_cutoff - timedelta(days=today_cutoff.weekday())

    summary = UsageSummary(
        daily_resets_at=_next_midnight_utc(now),
        weekly_resets_at=_next_monday_utc(now),
    )

    if not claude_dir.exists():
        return summary

    # requestId -> best (final) record: {ts, model, input, cache_read, cache_write, output}
    seen: dict[str, dict] = {}

    for jsonl_file in claude_dir.rglob("*.jsonl"):
        try:
            with open(jsonl_file, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    if entry.get("type") != "assistant":
                        continue

                    request_id = entry.get("requestId")
                    if not request_id:
                        continue

                    msg = entry.get("message", {})
                    usage = msg.get("usage", {})
                    if not usage:
                        continue

                    ts_str = entry.get("timestamp")
                    if not ts_str:
                        continue
                    try:
                        ts = datetime.fromisoformat(ts_str.rstrip("Z")).replace(tzinfo=timezone.utc)
                    except ValueError:
                        continue

                    stop_reason = msg.get("stop_reason")
                    model = msg.get("model", "")

                    record = {
                        "ts": ts,
                        "model": model,
                        "input": usage.get("input_tokens", 0),
                        "cache_read": usage.get("cache_read_input_tokens", 0),
                        "cache_write": usage.get("cache_creation_input_tokens", 0),
                        "output": usage.get("output_tokens", 0),
                        "is_final": stop_reason is not None,
                    }

                    existing = seen.get(request_id)
                    # Prefer final entries; among finals or non-finals, prefer later timestamps
                    if existing is None:
                        seen[request_id] = record
                    elif record["is_final"] and not existing["is_final"]:
                        seen[request_id] = record
                    elif record["is_final"] == existing["is_final"] and record["ts"] > existing["ts"]:
                        seen[request_id] = record

        except OSError:
            continue

    # Aggregate into periods
    for record in seen.values():
        ts = record["ts"]
        if ts < seven_day_cutoff:
            continue

        cost = _estimate_cost(record["model"], record["input"], record["cache_read"], record["cache_write"], record["output"])

        periods = [summary.seven_day]
        if ts >= week_cutoff:
            periods.append(summary.this_week)
        if ts >= today_cutoff:
            periods.append(summary.today)
        if ts >= five_hour_cutoff:
            periods.append(summary.five_hour)

        for period in periods:
            period.input_tokens += record["input"]
            period.cache_read_tokens += record["cache_read"]
            period.cache_write_tokens += record["cache_write"]
            period.output_tokens += record["output"]
            period.cost_usd += cost
            period.request_count += 1

    return summary


@dataclass
class RateLimits:
    five_hour_pct: float | None = None
    seven_day_pct: float | None = None
    sonnet_pct: float | None = None
    five_hour_resets_at: datetime | None = None
    seven_day_resets_at: datetime | None = None
    sonnet_resets_at: datetime | None = None
    # When the newest contributing reading was captured (UTC); None if no data.
    as_of: datetime | None = None


_WINDOWS = ("five_hour", "seven_day", "seven_day_sonnet")
_STALE_AFTER_S = 300   # passive data older than this triggers a live probe
_PROBE_TTL_S = 60      # never probe more often than this
_last_probe: float = 0.0


def _events_file(claude_home: Path | None = None) -> Path:
    return (claude_home or Path.home() / ".claude") / "state" / "rate_limit_events.json"


def record_rate_limit_event(info: dict, claude_home: Path | None = None) -> None:
    """Persist the latest rate_limit_event per rateLimitType for /status."""
    rtype = info.get("rateLimitType")
    if not rtype:
        return
    f = _events_file(claude_home)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    data[rtype] = {**info, "_recordedAt": time.time()}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data), encoding="utf-8")


def _to_dt(ts) -> datetime | None:
    """Epoch (s or ms) -> aware UTC datetime. A reset already in the past is None."""
    try:
        ts = float(ts)
        if ts > 1e11:  # milliseconds
            ts /= 1000
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return dt if dt > datetime.now(timezone.utc) else None  # stale reset = unknown


def _frac_pct(u) -> float | None:
    """utilization is a 0-1 fraction."""
    if isinstance(u, (int, float)) and not isinstance(u, bool):
        return u * 100
    return None


def _event_candidates(info: dict) -> dict[str, tuple[float, datetime]]:
    """window -> (pct, resets_at) readings contained in one rate_limit_event.

    Current CLIs nest per-window data under ``unifiedWindows``; older shapes put
    ``utilization`` or tokensLimit/tokensRemaining at the top level.
    """
    out: dict[str, tuple[float, datetime]] = {}
    for key, w in (info.get("unifiedWindows") or {}).items():
        if key in _WINDOWS and isinstance(w, dict):
            pct, reset = _frac_pct(w.get("utilization")), _to_dt(w.get("resetsAt"))
            if pct is not None and reset is not None:
                out[key] = (pct, reset)
    rtype = info.get("rateLimitType")
    if rtype in _WINDOWS and rtype not in out:
        pct = _frac_pct(info.get("utilization"))
        limit, rem = info.get("tokensLimit"), info.get("tokensRemaining")
        if pct is None and limit and rem is not None:
            pct = (limit - rem) / limit * 100
        reset = _to_dt(info.get("resetsAt"))
        if pct is not None and reset is not None:
            out[rtype] = (pct, reset)
    return out


def get_rate_limits(claude_home: Path | None = None) -> RateLimits:
    """Real quota percentages + reset times, newest valid reading per window.

    Sources: statusline.sh's rate_limits.json (5h/7d) and rate_limit_events.json
    (CLI rate_limit_event lines). A reading whose window has already reset is
    discarded (its percentage no longer applies).
    """
    base = claude_home or Path.home() / ".claude"
    best: dict[str, tuple[float, float, datetime, float]] = {}  # win -> (recorded, pct, reset, ...)

    def offer(win, pct, reset, recorded):
        if win not in best or recorded > best[win][0]:
            best[win] = (recorded, pct, reset, recorded)

    rl_file = base / "state" / "rate_limits.json"
    try:
        data = json.loads(rl_file.read_text(encoding="utf-8"))
        mtime = rl_file.stat().st_mtime
        for key in ("five_hour", "seven_day"):
            w = data.get(key) or {}
            pct, reset = w.get("used_percentage"), _to_dt(w.get("resets_at"))
            if isinstance(pct, (int, float)) and reset is not None:
                offer(key, float(pct), reset, mtime)
    except Exception:
        pass
    try:
        ev = json.loads(_events_file(claude_home).read_text(encoding="utf-8"))
    except Exception:
        ev = {}
    for info in ev.values():
        if not isinstance(info, dict):
            continue
        recorded = float(info.get("_recordedAt") or 0)
        for win, (pct, reset) in _event_candidates(info).items():
            offer(win, pct, reset, recorded)

    rl = RateLimits()
    for win, pct_attr, reset_attr in [
        ("five_hour", "five_hour_pct", "five_hour_resets_at"),
        ("seven_day", "seven_day_pct", "seven_day_resets_at"),
        ("seven_day_sonnet", "sonnet_pct", "sonnet_resets_at"),
    ]:
        if win in best:
            setattr(rl, pct_attr, best[win][1])
            setattr(rl, reset_attr, best[win][2])
    recs = [v[0] for v in best.values() if v[0] > 0]
    if recs:
        rl.as_of = datetime.fromtimestamp(max(recs), tz=timezone.utc)
    return rl


def rate_limits_stale(rl: RateLimits) -> bool:
    """True if any window is missing/unknown or the data is older than the threshold."""
    if rl.as_of is None or rl.five_hour_pct is None or rl.seven_day_pct is None:
        return True
    return (datetime.now(timezone.utc) - rl.as_of).total_seconds() > _STALE_AFTER_S


async def probe_rate_limits(claude_home: Path | None = None, timeout: float = 45.0) -> bool:
    """Make a minimal Claude CLI call to capture a fresh rate_limit_event.

    Throttled to one probe per _PROBE_TTL_S. Returns True if an event was recorded.
    """
    global _last_probe
    now = time.monotonic()
    if _last_probe and now - _last_probe < _PROBE_TTL_S:
        return False
    _last_probe = now
    import asyncio, tempfile
    cmd = ["claude", "-p", "ok", "--model", "haiku", "--verbose",
           "--output-format", "stream-json", "--no-session-persistence", "--tools", ""]
    got = False
    try:
        with tempfile.TemporaryDirectory(prefix="bc-probe-") as tmp:
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=tmp, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return False
        for line in out.decode("utf-8", "replace").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") == "rate_limit_event":
                record_rate_limit_event(d.get("rate_limit_info") or {}, claude_home)
                got = True
    except Exception:
        log.warning("rate-limit probe failed", exc_info=True)
    return got


def fmt_reset(dt: datetime | None) -> str:
    """e.g. 'Sat Dec 5, 3:10 PM (in 2.1h)' in local time; '' if unknown."""
    if dt is None:
        return ""
    local = dt.astimezone()
    return f"{local.strftime('%a %b %d, %I:%M %p').replace(' 0', ' ')} ({fmt_time_until(dt)})"


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def fmt_time_until(dt: datetime) -> str:
    """Returns a human-readable 'in X.Xh' string until dt."""
    now = datetime.now(timezone.utc)
    delta = dt - now
    if delta.total_seconds() <= 0:
        return "now"
    hours = delta.total_seconds() / 3600
    return f"in {hours:.1f}h"
