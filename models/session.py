from dataclasses import dataclass
from datetime import datetime


@dataclass
class StreamEvent:
    type: str  # "text", "tool_use", "error", "result", "rate_limit", "cancelled", "agent_start", "agent_progress", "agent_end"
    content: str = ""
    session_id: str | None = None
    cost_usd: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    context_window: int | None = None
    model: str | None = None
    # Rate limit info from rate_limit_event (attached to result event).
    # Maps rateLimitType -> resetsAt (Unix timestamp), e.g.:
    #   {"seven_day_sonnet": 1775246400, "daily_opus": 1775203200}
    rate_limits: dict | None = None
    # Sub-agent fields, set on agent_start / agent_progress / agent_end events.
    # agent_id is the Agent tool_use id, which keys every sub-agent system event.
    agent_id: str | None = None
    agent_name: str | None = None      # the agent's description
    tool_name: str | None = None       # latest tool the agent used (agent_progress)
    background: bool = False
    tool_count: int | None = None
    duration_ms: int | None = None


@dataclass
class CliSessionInfo:
    """Metadata about a CLI session discovered on disk."""
    session_id: str
    timestamp: datetime
    first_message: str  # preview of the first user message
    file_path: str  # absolute path to the JSONL file
    feature: str | None = None  # feature name if already linked
