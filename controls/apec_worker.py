#!/usr/bin/env python3
"""Run one approved task through a worker and write what it did.

The planner (Claude Code on Opus 5.5, low effort) keeps the plan and the checks and
never edits code; the worker only implements the task it is given.

Every role runs on Claude Code (`claude -p`). Opus is never a worker. Each role picks a model:

  heavy    Sonnet 5.5, medium effort: complex, multi-file, or hard-to-find work
  focused  Sonnet 5.5, medium effort: one clear feature, fix, or test
  ui       Sonnet 5.5, medium effort: open the app and check screens, buttons, layouts
  light    Haiku 5.5, medium effort: low-level work (rename, small text fix, config line)

    python3 apec_worker.py --project . --role heavy --task-file task.md --out result.json

The worker runs in the project in auto permission mode under the installed APEC hooks.
The result file holds the engine, the worker's final report, the files that changed,
the token usage, and the exit status. The planner must
still read the diff and run the acceptance check itself.
"""

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apec_lock import heavy_lock, holder

SOURCE = Path(__file__).resolve().parents[1]
CLAUDE_ROLES: dict[str, tuple[str, str]] = {
    "heavy": ("claude-sonnet-5-5", "medium"),
    "focused": ("claude-sonnet-5-5", "medium"),
    "ui": ("claude-sonnet-5-5", "medium"),
    "light": ("claude-haiku-5-5", "medium"),
}


def worker_prompt(task: str) -> str:
    return (
        f"You are the APEC worker for one approved task. Read {SOURCE / 'SKILL.md'} only as needed; "
        "it is a reference directory, not the project. The plan is already approved by the user: "
        "do not ask for plan approval, do not delegate to another agent, and do not plan other work. "
        "Implement exactly this task inside the current project, run its check, and finish with a short "
        "report: files changed, the check you ran and its result, and anything left undone.\n\nTask:\n" + task
    )


def claude_command(model: str, effort: str, task: str) -> list[str]:
    return ["claude", "-p", "--agent", "apec-coding", "--model", model, "--effort", effort,
            "--permission-mode", "auto", "--output-format", "json", worker_prompt(task)]


def notify(text: str) -> None:
    """Best-effort macOS notification; silent elsewhere, on any error, or when APEC_NO_NOTIFY=1."""
    if os.environ.get("APEC_NO_NOTIFY") == "1" or sys.platform != "darwin" or not shutil.which("osascript"):
        return
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    try:
        subprocess.run(["osascript", "-e", f'display notification "{escaped}" with title "APEC"'],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=False)
    except Exception:
        pass


def changed_files(project: Path) -> dict[str, str]:
    """Content hashes for changed Git paths, including untracked files and symlinks."""
    status = subprocess.run(["git", "status", "--porcelain=v1", "-z", "-uall"], cwd=project,
                            capture_output=True, check=False).stdout.split(b"\0")
    paths: set[bytes] = set()
    index = 0
    while index < len(status):
        entry = status[index]
        index += 1
        if len(entry) < 4:
            continue
        paths.add(entry[3:])
        if (entry[:2].strip().find(b"R") >= 0 or entry[:2].strip().find(b"C") >= 0) and index < len(status):
            paths.add(status[index])
            index += 1
    result: dict[str, str] = {}
    for encoded in paths:
        name = os.fsdecode(encoded)
        path = project / name
        try:
            content = b"symlink\0" + os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
            result[name] = hashlib.sha256(content).hexdigest()
        except (FileNotFoundError, IsADirectoryError):
            result[name] = "<absent>"
        except OSError:
            result[name] = "<unreadable>"
    return result


def summarize_claude(output: str) -> dict[str, Any]:
    """Final report and token usage from `claude -p --output-format json`."""
    try:
        result = json.loads(output)
    except ValueError:
        return {"report": output.strip()[-2000:], "usage": None}
    if not isinstance(result, dict):
        return {"report": "", "usage": None}
    return {"report": str(result.get("result") or ""), "usage": result.get("usage")}


GRACE_SECONDS = 5.0


def stop_group(child: "subprocess.Popen[str]") -> None:
    """End the child and everything it started: SIGTERM to its group, SIGKILL after a grace period."""
    if os.name != "posix":
        child.kill()
        child.wait()
        return
    for sig, wait in ((signal.SIGTERM, GRACE_SECONDS), (signal.SIGKILL, None)):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            break
        except PermissionError:
            break
        if wait is not None:
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and group_alive(child.pid):
                time.sleep(0.05)
            if not group_alive(child.pid):
                break
    child.wait()


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def run(command: list[str], project: Path, timeout: float) -> tuple[str, str, int]:
    """Run the engine in its own process group so killing this launcher never leaves it running."""
    posix = os.name == "posix"
    try:
        child = subprocess.Popen(command, cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, stdin=subprocess.DEVNULL, start_new_session=posix,
                                 env={**os.environ, "APEC_WORKER": "1"})
    except OSError as error:
        return "", str(error), -1

    def on_signal(number: int, _frame: object) -> None:
        stop_group(child)
        raise SystemExit(128 + number)

    previous: dict[int, Any] = {}
    if posix and threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGINT", "SIGHUP"):
            number = getattr(signal, name)
            previous[number] = signal.signal(number, on_signal)
    try:
        try:
            stdout, stderr = child.communicate(timeout=timeout)
            return stdout, stderr, child.returncode
        except subprocess.TimeoutExpired:
            stop_group(child)
            stdout, stderr = child.communicate()
            return stdout or "", stderr or f"Worker timed out after {timeout:g} seconds.", -1
    finally:
        if child.poll() is None:
            stop_group(child)
        for number, handler in previous.items():
            signal.signal(number, handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--role", choices=sorted(CLAUDE_ROLES), required=True)
    parser.add_argument("--task-file", type=Path, required=True, help="the task, its files and its check")
    parser.add_argument("--out", type=Path, required=True, help="where to write the result JSON")
    parser.add_argument("--model", help="override the role's model")
    parser.add_argument("--effort", help="override the role's reasoning effort")
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--dry-run", action="store_true", help="print the first command without starting a model")
    args = parser.parse_args()
    project = args.project.resolve()
    task = args.task_file.read_text(encoding="utf-8")
    model, effort = CLAUDE_ROLES[args.role]
    model, effort = args.model or model, args.effort or effort
    command = claude_command(model, effort, task)
    if args.dry_run:
        print(json.dumps(command, ensure_ascii=False, indent=2))
        return 0
    with heavy_lock(0, "") as free:  # only to learn whether we must wait
        pass
    if not free:
        print(f"waiting for {holder() or 'another heavy job'}", file=sys.stderr)
    with heavy_lock(None, f"apec worker {args.role} {project.name}"), \
            tempfile.TemporaryDirectory(prefix="apec-worker-lock-") as scratch:
        # What the worker starts gets its own lock file, so nothing it runs can wait on ours.
        previous_lock = os.environ.get("APEC_HEAVY_LOCK")
        os.environ["APEC_HEAVY_LOCK"] = str(Path(scratch) / "inner-heavy.lock")
        try:
            return work(args, project, model, effort, command)
        finally:
            if previous_lock is None:
                os.environ.pop("APEC_HEAVY_LOCK", None)
            else:
                os.environ["APEC_HEAVY_LOCK"] = previous_lock


def work(args: argparse.Namespace, project: Path, model: str, effort: str, command: list[str]) -> int:
    before = changed_files(project)
    notify(f"{args.task_file.name}: started ({args.role})")
    start = time.monotonic()
    try:
        stream, stderr, code = run(command, project, args.timeout)
    except SystemExit as stop:  # this launcher was signalled
        notify(f"{args.task_file.name}: failed (exit {stop.code})")
        raise
    summary = summarize_claude(stream)
    if code != 0 and not summary["report"].strip():
        summary["report"] = (stderr or stream)[-2000:]
    result = {"role": args.role, "engine": "claude", "model": model, "effort": effort,
              "exit": code, "seconds": round(time.monotonic() - start), "changed": sorted(
                  name for name, digest in changed_files(project).items() if before.get(name) != digest),
              "stderr": stderr, **summary}
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("role", "engine", "model", "exit", "seconds", "changed")},
                     ensure_ascii=False), flush=True)
    notify(f"{args.task_file.name}: done in {result['seconds']} s" if code == 0
           else f"{args.task_file.name}: failed (exit {code})")
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
