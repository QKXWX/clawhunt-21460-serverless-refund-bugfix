"""Run all four validation checks and assert their expected outcomes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def last_lines(text: str, count: int = 8) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return "\n".join(lines[-count:])


def main() -> int:
    checks: list[tuple[str, list[str], int]] = [
        (
            "initial workspace basic tests pass",
            [PYTHON, "-m", "unittest", "discover", "-s", "workspace/tests", "-t", "workspace", "-v"],
            0,
        ),
        (
            "initial workspace fails advanced verifier",
            [PYTHON, "verifier/run.py", "--target", "workspace"],
            1,
        ),
        (
            "reference solution passes verifier",
            [PYTHON, "verifier/run.py", "--target", "solution"],
            0,
        ),
        (
            "alternative correct implementation passes verifier",
            [PYTHON, "verifier/run.py", "--target", "verifier/alt_solution"],
            0,
        ),
    ]

    all_ok = True
    for name, command, expected_code in checks:
        completed = run(command)
        ok = completed.returncode == expected_code
        all_ok = all_ok and ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name} (exit {completed.returncode})")
        if not ok:
            print(f"expected exit {expected_code}")
            print(last_lines(completed.stdout + "\n" + completed.stderr))

    print("All verification expectations met." if all_ok else "Verification expectations were not met.")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
