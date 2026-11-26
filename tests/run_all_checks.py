#!/usr/bin/env python3
"""Run every APEC check in one command and exit 0 only if all of them pass.

    python3 tests/run_all_checks.py

Steps run in order and all of them run even when one fails. A missing tool
(ruff, mypy) is a FAIL, never a skip, and a check that leaves no result behind
(no tests ran, no JSON written) is a FAIL. Nothing is installed. Works from any
working directory. The whole run holds the machine heavy lock (controls/apec_lock.py),
so it never overlaps a release, a Stop-hook verify or a worker; its steps get their own lock file.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controls"))
from apec_lock import heavy_lock, holder  # noqa: E402

TAIL_LINES = 25


@dataclass(frozen=True)
class Step:
    name: str
    cmd: tuple[str, ...]            # "{out}" is replaced by a fresh result directory
    tool: str | None = None         # cmd[0] is resolved as this executable when set
    result_file: str | None = None  # must exist and be non-empty in the result directory
    result_pattern: str | None = None  # must match the combined output


def default_steps() -> list[Step]:
    py = sys.executable
    return [
        Step("unittest", (py, "-m", "unittest", "discover", "-s", "tests"),
             result_pattern=r"Ran [1-9]\d* tests?"),
        Step("live controls", (py, "tests/run_live_control_check.py", "--output", "{out}/live.json"),
             result_file="live.json"),
        Step("mutation check", (py, "tests/run_mutation_check.py", "--output", "{out}/mutation.json"),
             result_file="mutation.json"),
        Step("ruff", ("ruff", "check", "."), tool="ruff"),
        Step("mypy", ("mypy", "--ignore-missing-imports", "."), tool="mypy"),
    ]


def find_tool(name: str) -> str | None:
    """The running Python's scripts directory first, then PATH."""
    dirs = [sysconfig.get_path("scripts"), str(Path(sys.executable).parent)]
    local = shutil.which(name, path=os.pathsep.join(d for d in dirs if d))
    return local or shutil.which(name)


def run_step(step: Step, cwd: Path, env: dict[str, str] | None = None) -> tuple[bool, str]:
    cmd = list(step.cmd)
    if step.tool:
        found = find_tool(step.tool)
        if not found:
            return False, f"{step.tool} not found in the Python scripts dir or on PATH; install requirements-dev.txt"
        cmd[0] = found
    with tempfile.TemporaryDirectory() as out:
        cmd = [part.replace("{out}", out) for part in cmd]
        try:
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env)
        except OSError as error:
            return False, f"could not start {cmd[0]}: {error}"
        output = proc.stdout + proc.stderr
        if proc.returncode != 0:
            return False, f"exit {proc.returncode}\n{output}"
        if step.result_file:
            produced = Path(out) / step.result_file
            if not produced.is_file() or produced.stat().st_size == 0:
                return False, f"no result: {step.result_file} was not written\n{output}"
        if step.result_pattern and not re.search(step.result_pattern, output):
            return False, f"no result: output lacks /{step.result_pattern}/\n{output}"
        return True, output


def run_all(steps: list[Step], cwd: Path = ROOT, env: dict[str, str] | None = None) -> list[tuple[str, bool, float, str]]:
    results = []
    for step in steps:
        start = time.monotonic()
        ok, detail = run_step(step, cwd, env)
        results.append((step.name, ok, time.monotonic() - start, detail))
    return results


def report(results: list[tuple[str, bool, float, str]]) -> None:
    for name, ok, _, detail in results:
        if not ok:
            tail = "\n".join(detail.strip().splitlines()[-TAIL_LINES:])
            print(f"--- {name} failed ---\n{tail}\n")
    width = max((len(name) for name, *_ in results), default=4)
    print(f"{'step'.ljust(width)}  result  seconds")
    for name, ok, seconds, _ in results:
        print(f"{name.ljust(width)}  {'PASS' if ok else 'FAIL'}    {seconds:7.1f}")
    failed = [name for name, ok, *_ in results if not ok]
    print("all checks passed" if not failed else f"FAILED: {', '.join(failed)}")


def main(steps: list[Step] | None = None) -> int:
    current = holder()
    if current:
        print(f"waiting for: {current}", flush=True)
    with heavy_lock(None, "apec all-checks"), tempfile.TemporaryDirectory() as scratch:
        # Hooks and tests inside the checks get their own lock file, so they never wait on ours.
        env = dict(os.environ, APEC_HEAVY_LOCK=str(Path(scratch) / "inner-heavy.lock"))
        results = run_all(default_steps() if steps is None else steps, env=env)
    report(results)
    return 0 if results and all(ok for _, ok, *_ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
