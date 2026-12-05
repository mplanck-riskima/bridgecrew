"""Synchronous git worktree helpers for per-agent isolated checkouts."""
import re
import subprocess
from pathlib import Path


class WorktreeError(Exception):
    """Raised when a git worktree operation fails; carries git's stderr."""


_SAFE = re.compile(r"[A-Za-z0-9._-]+")


def _valid(part: str) -> bool:
    return bool(_SAFE.fullmatch(part)) and ".." not in part


def repair_hint(project: str, worktree: str | Path) -> str:
    """Advice for a worktree kept when its project was archived (the bot never runs this)."""
    return (f"After `/archive-project` the repository lives in `.archived/{project}`; to reconnect "
            f"the kept worktree run `git worktree repair {worktree}` from `.archived/{project}`.")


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


def is_valid_base(project_dir: Path, base: str) -> bool:
    """True iff base is a non-option ref that resolves to a commit in project_dir."""
    if not base or base.startswith("-"):
        return False
    r = _git(project_dir, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base}^{{commit}}")
    return r.returncode == 0


def create_worktree(
    project_dir: Path, project: str, name: str, base_branch: str
) -> tuple[Path, str]:
    project_dir = Path(project_dir)
    if not _valid(project):
        raise WorktreeError(
            f"Project name {project!r} can't be used for a worktree (allowed: letters, digits, '.', '_', '-')")
    if not _valid(name):
        raise WorktreeError(f"Invalid agent name for a worktree: {name!r}")
    if not base_branch or base_branch.startswith("-"):
        raise WorktreeError(f"Invalid base branch: {base_branch!r}")
    root = (project_dir / ".." / ".agent-worktrees").resolve()
    path = (root / f"{project}-{name}").resolve()
    if path.parent != root or path.name != f"{project}-{name}":
        raise WorktreeError(f"Worktree path escapes {root}: {path}")
    branch = f"agent/{name}"
    if branch_exists(project_dir, branch):
        raise WorktreeError(f"Branch '{branch}' already exists")
    root.mkdir(parents=True, exist_ok=True)
    # "--" ends option parsing: neither the path nor the base can be read as a flag.
    r = _git(project_dir, "worktree", "add", "-b", branch, "--", str(path), base_branch)
    if r.returncode != 0:
        # git creates the branch before checking out; a failure after that (e.g. the path
        # already exists) leaves it behind. It did not exist above, so it is ours to delete.
        if branch_exists(project_dir, branch):
            _git(project_dir, "branch", "-D", branch)
        raise WorktreeError(r.stderr.strip())
    return path, branch


def delete_branch(project_dir: Path, branch: str) -> None:
    """Force-delete a local agent branch (only used to roll back a branch a spawn just created)."""
    if not branch.startswith("agent/") or not _valid(branch[len("agent/"):]):
        raise WorktreeError(f"Refusing to delete non-agent branch {branch!r}")
    r = _git(project_dir, "branch", "-D", branch)
    if r.returncode != 0:
        raise WorktreeError(r.stderr.strip())


def branch_has_new_commits(project_dir: Path, branch: str, base: str) -> bool:
    """True if branch has commits not on base (or that can't be determined - keep it then)."""
    if not base or base.startswith("-"):
        return True
    r = _git(project_dir, "rev-list", "--count", f"{base}..{branch}", "--")
    if r.returncode != 0:
        return True
    return r.stdout.strip() != "0"


def is_dirty(worktree: Path) -> bool:
    if not Path(worktree).is_dir():
        raise WorktreeError(f"Worktree directory missing: {worktree}")
    r = _git(worktree, "status", "--porcelain")
    if r.returncode != 0:
        raise WorktreeError(r.stderr.strip())
    return bool(r.stdout.strip())


def remove_worktree(project_dir: Path, worktree: Path) -> None:
    root = (Path(project_dir) / ".." / ".agent-worktrees").resolve()
    if Path(worktree).resolve().parent != root:
        raise WorktreeError(f"Worktree {worktree} is not under {root} (escapes)")
    if is_dirty(worktree):
        raise WorktreeError(f"Worktree {worktree} has uncommitted changes")
    r = _git(project_dir, "worktree", "remove", str(worktree))
    if r.returncode != 0:
        raise WorktreeError(r.stderr.strip())
