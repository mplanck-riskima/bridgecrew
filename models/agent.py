from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


@dataclass
class Agent:
    thread_id: int
    project: str
    name: str
    feature_name: str
    cwd: str
    worktree: str | None = None
    branch: str | None = None
    base_branch: str | None = None
    session_id: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: str = "active"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Agent":
        return cls(
            thread_id=int(data["thread_id"]),
            project=data["project"],
            name=data["name"],
            feature_name=data["feature_name"],
            cwd=data["cwd"],
            worktree=data.get("worktree"),
            branch=data.get("branch"),
            base_branch=data.get("base_branch"),
            session_id=data.get("session_id", ""),
            created_at=data.get("created_at") or datetime.now(timezone.utc).isoformat(),
            status=data.get("status", "active"),
        )
