"""Synchronous git worktree helpers for per-agent isolated checkouts."""
import subprocess
from pathlib import Path


class WorktreeError(Exception):
    """Raised when a git worktree operation fails; carries git's stderr."""


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True
    )


def current_branch(project_dir: Path) -> str:
    r = _git(project_dir, "rev-parse", "--abbrev-ref", "HEAD")
    if r.returncode != 0:
        raise WorktreeError(r.stderr.strip())
    return r.stdout.strip()


def branch_exists(project_dir: Path, branch: str) -> bool:
    r = _git(project_dir, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    return r.returncode == 0


def create_worktree(
    project_dir: Path, project: str, name: str, base_branch: str
) -> tuple[Path, str]:
    project_dir = Path(project_dir)
    root = (project_dir / ".." / ".agent-worktrees").resolve()
    path = (root / f"{project}-{name}").resolve()
    if path.parent != root:
        raise WorktreeError(f"Worktree path escapes {root}: {path}")
    branch = f"agent/{name}"
    if branch_exists(project_dir, branch):
        raise WorktreeError(f"Branch '{branch}' already exists")
    root.mkdir(parents=True, exist_ok=True)
    r = _git(project_dir, "worktree", "add", str(path), "-b", branch, base_branch)
    if r.returncode != 0:
        raise WorktreeError(r.stderr.strip())
    return path, branch


def is_dirty(worktree: Path) -> bool:
    r = _git(worktree, "status", "--porcelain")
    if r.returncode != 0:
        raise WorktreeError(r.stderr.strip())
    return bool(r.stdout.strip())


def remove_worktree(project_dir: Path, worktree: Path) -> None:
    if is_dirty(worktree):
        raise WorktreeError(f"Worktree {worktree} has uncommitted changes")
    r = _git(project_dir, "worktree", "remove", str(worktree))
    if r.returncode != 0:
        raise WorktreeError(r.stderr.strip())
