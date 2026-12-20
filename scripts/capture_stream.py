"""Capture a raw Claude CLI stream-json run to a file (used for test fixtures).

Usage: python scripts/capture_stream.py OUT.jsonl [PROMPT]
Runs `claude -p` in a fresh temp directory so the run can't touch the repo.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_PROMPT = (
    "Use the Agent tool to spawn two agents in parallel (each lists the files in "
    "the current directory and reports the count), then spawn a third agent with "
    "run_in_background=true that sleeps 5 seconds then says done. "
    "Report when all three have finished."
)


def main() -> int:
    out = Path(sys.argv[1]).resolve()
    prompt = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_PROMPT
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "a.txt").write_text("a")
        (Path(tmp) / "b.txt").write_text("b")
        proc = subprocess.run(
            ["claude", "-p", "--verbose", "--output-format", "stream-json",
             "--dangerously-skip-permissions", prompt],
            cwd=tmp, capture_output=True, text=True, encoding="utf-8", timeout=600,
        )
    out.write_text(proc.stdout, encoding="utf-8")
    print(f"wrote {out} ({len(proc.stdout.splitlines())} lines), exit={proc.returncode}")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
