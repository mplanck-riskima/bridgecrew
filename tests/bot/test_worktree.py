import subprocess
from pathlib import Path

import pytest

from core import worktree
from core.worktree import WorktreeError


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    _git(proj, "init")
    _git(proj, "config", "user.name", "Test")
    _git(proj, "config", "user.email", "t@example.com")
    _git(proj, "config", "commit.gpgsign", "false")
    (proj / "a.txt").write_text("hi")
    _git(proj, "add", "a.txt")
    _git(proj, "commit", "-m", "init")
    return proj


def test_create_worktree_makes_branch_and_dir(repo):
    base = worktree.current_branch(repo)
    path, branch = worktree.create_worktree(repo, "proj", "alpha", base)
    assert branch == "agent/alpha"
    assert path.is_dir()
    assert (path / "a.txt").exists()
    assert worktree.branch_exists(repo, "agent/alpha")
    assert worktree.current_branch(path) == "agent/alpha"


def test_create_refuses_existing_branch(repo):
    base = worktree.current_branch(repo)
    _git(repo, "branch", "agent/beta")
    with pytest.raises(WorktreeError):
        worktree.create_worktree(repo, "proj", "beta", base)
    assert not (repo.parent / ".agent-worktrees" / "proj-beta").exists()


def test_is_dirty_detects_untracked_and_modified(repo):
    base = worktree.current_branch(repo)
    path, _ = worktree.create_worktree(repo, "proj", "gamma", base)
    assert not worktree.is_dirty(path)
    (path / "new.txt").write_text("x")
    assert worktree.is_dirty(path)
    (path / "new.txt").unlink()
    assert not worktree.is_dirty(path)
    (path / "a.txt").write_text("changed")
    assert worktree.is_dirty(path)


def test_remove_keeps_branch(repo):
    base = worktree.current_branch(repo)
    path, branch = worktree.create_worktree(repo, "proj", "delta", base)
    worktree.remove_worktree(repo, path)
    assert not path.exists()
    assert worktree.branch_exists(repo, branch)


def test_remove_refuses_dirty(repo):
    base = worktree.current_branch(repo)
    path, _ = worktree.create_worktree(repo, "proj", "eps", base)
    (path / "junk.txt").write_text("x")
    with pytest.raises(WorktreeError):
        worktree.remove_worktree(repo, path)
    assert path.exists()


def test_path_stays_under_agent_worktrees(repo):
    base = worktree.current_branch(repo)
    path, _ = worktree.create_worktree(repo, "proj", "zeta", base)
    root = (repo.parent / ".agent-worktrees").resolve()
    assert path.resolve().parent == root


@pytest.mark.parametrize("bad", ["../../escape", "x/../y", "..", "a/b"])
def test_create_rejects_escaping_name(repo, bad):
    base = worktree.current_branch(repo)
    with pytest.raises(WorktreeError, match="escapes|nvalid"):
        worktree.create_worktree(repo, "proj", bad, base)
    assert not (repo.parent / ".agent-worktrees").exists()
    assert not (repo.parent / "escape").exists()
    out = subprocess.run(["git", "branch", "--list", "agent/*"], cwd=repo,
                         capture_output=True, text=True).stdout
    assert out.strip() == ""


def test_remove_refuses_outside_root(repo, tmp_path):
    with pytest.raises(WorktreeError, match="escapes"):
        worktree.remove_worktree(repo, tmp_path)


def test_is_dirty_missing_dir_raises(tmp_path):
    with pytest.raises(WorktreeError):
        worktree.is_dirty(tmp_path / "nope")


@pytest.mark.parametrize("bad", ["--force", "--detach", "-b", ""])
def test_create_refuses_option_like_base(repo, bad):
    with pytest.raises(WorktreeError):
        worktree.create_worktree(repo, "proj", "opt", bad)
    assert not worktree.branch_exists(repo, "agent/opt")
    assert not (repo.parent / ".agent-worktrees" / "proj-opt").exists()


def test_is_valid_base(repo):
    base = worktree.current_branch(repo)
    assert worktree.is_valid_base(repo, base)
    assert worktree.is_valid_base(repo, "HEAD")
    assert not worktree.is_valid_base(repo, "--force")
    assert not worktree.is_valid_base(repo, "-b")
    assert not worktree.is_valid_base(repo, "no-such-branch")
    assert not worktree.is_valid_base(repo, "")


def test_create_failure_after_branch_creation_deletes_new_branch(repo):
    base = worktree.current_branch(repo)
    blocker = repo.parent / ".agent-worktrees" / "proj-blocked"
    blocker.mkdir(parents=True)
    (blocker / "junk.txt").write_text("x")
    with pytest.raises(WorktreeError):
        worktree.create_worktree(repo, "proj", "blocked", base)
    assert not worktree.branch_exists(repo, "agent/blocked")
    assert (blocker / "junk.txt").exists()


def test_delete_branch_refuses_non_agent_branch(repo):
    base = worktree.current_branch(repo)
    with pytest.raises(WorktreeError):
        worktree.delete_branch(repo, base)
    assert worktree.branch_exists(repo, base)
