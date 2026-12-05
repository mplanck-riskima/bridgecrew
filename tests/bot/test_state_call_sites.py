"""Guard: no function may load project state, await, then save it.

Any read-modify-write of shared project state must go through
``core.state.update_project_state`` so the mutation is atomic with respect to
other coroutines/threads touching the same state file.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FILES = [
    "discord_cogs/claude_prompt.py",
    "discord_cogs/features.py",
    "discord_cogs/status.py",
    "discord_cogs/personas.py",
    "core/project_manager.py",
]

LOAD_NAME = "load_project_state"
SAVE_NAME = "save_project_state"
LOAD_PREFIXES = ("_lps",)
SAVE_PREFIXES = ("_sps", "_save_ps", "_save_state")


def _collect_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    loads, saves = {LOAD_NAME}, {SAVE_NAME}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "core.state":
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name == LOAD_NAME:
                    loads.add(bound)
                elif alias.name == SAVE_NAME:
                    saves.add(bound)
    return loads, saves


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _own_nodes(func: ast.AST):
    """Yield nodes in func's body, not descending into nested defs/classes."""
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _pos(node: ast.AST) -> tuple[int, int]:
    return (node.lineno, node.col_offset)


def find_offenders(source: str) -> list[str]:
    tree = ast.parse(source)
    loads, saves = _collect_aliases(tree)

    def is_load(name: str | None) -> bool:
        return bool(name) and (name in loads or name.startswith(LOAD_PREFIXES))

    def is_save(name: str | None) -> bool:
        return bool(name) and (name in saves or name.startswith(SAVE_PREFIXES))

    offenders = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        load_pos, save_pos, await_pos = [], [], []
        for node in _own_nodes(func):
            if isinstance(node, ast.Await):
                await_pos.append(_pos(node))
            elif isinstance(node, ast.Call):
                name = _call_name(node)
                if is_load(name):
                    load_pos.append(_pos(node))
                elif is_save(name):
                    save_pos.append(_pos(node))
        for sp in sorted(save_pos):
            for lp in sorted(load_pos):
                if lp >= sp:
                    break
                bad = [a for a in await_pos if lp < a < sp]
                if bad:
                    offenders.append(
                        f"{func.name} (load L{lp[0]}, await L{bad[0][0]}, save L{sp[0]})"
                    )
                    break
    return offenders


def test_detector_catches_aliases():
    src = (
        "async def f(d):\n"
        "    from core.state import load_project_state as _x, save_project_state as _y\n"
        "    s = _x(d)\n"
        "    await g()\n"
        "    _y(d, s)\n"
        "async def ok(d):\n"
        "    s = load_project_state(d)\n"
        "    save_project_state(d, s)\n"
        "    await g()\n"
    )
    assert find_offenders(src) == ["f (load L3, await L4, save L5)"]


@pytest.mark.parametrize("rel", FILES)
def test_no_load_await_save_pattern(rel):
    source = (ROOT / rel).read_text(encoding="utf-8")
    offenders = find_offenders(source)
    assert not offenders, f"{rel}: load→await→save in: " + "; ".join(offenders)


def find_direct_saves(source: str) -> list[str]:
    """Every save call site (shared state writes must use update_project_state)."""
    tree = ast.parse(source)
    _, saves = _collect_aliases(tree)
    hits = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in _own_nodes(func):
            if isinstance(node, ast.Call):
                name = _call_name(node)
                if name and (name in saves or name.startswith(SAVE_PREFIXES)):
                    hits.append(f"{func.name} L{node.lineno}")
    return sorted(hits)


@pytest.mark.parametrize("rel", FILES)
def test_no_direct_save_project_state(rel):
    source = (ROOT / rel).read_text(encoding="utf-8")
    hits = find_direct_saves(source)
    assert not hits, f"{rel}: direct save_project_state (use update_project_state): " + "; ".join(hits)
