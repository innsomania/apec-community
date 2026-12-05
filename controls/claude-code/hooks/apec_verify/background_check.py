"""Background work: no turn end while it runs, no second heavy job beside it.

Transcript format (Claude Code): a `tool_use` with `input.run_in_background == true` gets a `tool_result` saying
"running in background with ID: <id>" (or "moved to the background (ID: <id>)", "agentId: <id>"); its end arrives
as a `<task-notification>` with `<task-id>`, `<tool-use-id>` and `<status>` in a queue-operation, attachment or
user entry.
Exception: a background job whose command starts a dev or preview server does not block turn end.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from .claim_check import _blocks, _entries, _is_prompt

STOP_REASON = ("Wait for the background work in this turn and report its result; "
               "do not promise a later report.")
BUSY_REASON = "{label} is still running. Wait for it to finish first; run one heavy job at a time."
HEAVY_MARKERS = ("simctl boot", "open -a simulator", "emulator -avd", "flutter run", "flutter test")
ID_PATTERN = re.compile(r"(?:with ID|\(ID|agentId|task_id|task id)\s*[:=]?\s*[:]?\s*([A-Za-z0-9_-]{6,})", re.I)
ASYNC_AGENT = "Async agent launched successfully"
MAX_AGE = timedelta(hours=2)
STOP_TOOLS = ("TaskStop", "KillShell", "KillBash")  # a stopped job sends no completion notice
DENIAL_PATTERN = re.compile(r"hook (?:error|denied|blocked)|PreToolUse:\w+ hook|"
                            r"is still running\. Wait for it to finish first", re.I)
DONE_PATTERN = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
# matched only where a command starts, so e.g. `npm install vite` is not a server
SERVER_PATTERN = re.compile(
    r"(?:^|[;&|(\n])\s*(?:\w+=\S*\s+)*(?:(?:nohup|npx|bunx|bundle exec|python3? -m)\s+)?"
    r"(?:(?:npm|pnpm|yarn|bun) run (?:dev|start|preview|serve)|(?:bun|pnpm|yarn) dev"
    r"|vite(?![^;&|\n]*\sbuild\b)|next (?:dev|start)|astro dev|python3? -m http\.server"
    r"|flask run|uvicorn|rails (?:s|server)|php -S|serve|expo start)(?=$|[\s;&|):])")


def _result_text(block: dict[str, Any]) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def _label(tool_input: dict[str, Any]) -> str:
    text = tool_input.get("description") or tool_input.get("command") or tool_input.get("prompt") or "background job"
    return str(text).strip().splitlines()[0][:80] if str(text).strip() else "background job"


def _jobs(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Background jobs in order: label, tool-use id, task id (or ""), start index, started and finished flags.

    A job started with `run_in_background` also carries its `input.command` (or "").
    """
    jobs: dict[str, dict[str, Any]] = {}
    agents: dict[str, str] = {}
    stops: dict[str, str] = {}  # stop call's tool-use id -> id of the job it stops
    for index, entry in enumerate(entries):
        stamp = entry.get("timestamp")
        for block in _blocks(entry):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") in STOP_TOOLS \
                    and isinstance(block.get("input"), dict):
                given = block["input"]
                target = given.get("task_id") or given.get("shell_id") or given.get("bash_id")
                if target:
                    stops[str(block.get("id"))] = str(target)
                continue
            if block.get("type") == "tool_result" and str(block.get("tool_use_id")) in stops:
                if block.get("is_error") is not True:
                    target = stops[str(block["tool_use_id"])]
                    for job in jobs.values():
                        if target in (job["task"], job["tool"]):
                            job["done"] = True
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("input"), dict) \
                    and block["input"].get("description"):
                agents[str(block.get("id"))] = _label(block["input"])
            if block.get("type") == "tool_result" and _result_text(block).startswith(ASYNC_AGENT):
                found = ID_PATTERN.search(_result_text(block))
                if found:
                    key = str(block.get("tool_use_id"))
                    jobs[key] = {"label": agents.get(key, "background agent"), "tool": key, "task": found.group(1),
                                 "start": index, "started": True, "done": False, "time": stamp}
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("input"), dict) \
                    and block["input"].get("run_in_background") is True:
                # not running yet: the call may still be under the PreToolUse check, or get denied
                jobs[str(block.get("id"))] = {"label": _label(block["input"]), "tool": str(block.get("id")),
                                              "task": "", "start": index, "started": False, "done": False,
                                              "time": stamp, "command": str(block["input"].get("command") or "")}
            elif block.get("type") == "tool_result" and str(block.get("tool_use_id")) in jobs:
                if block.get("is_error") is True or DENIAL_PATTERN.search(_result_text(block)):
                    continue
                jobs[str(block["tool_use_id"])]["started"] = True
                found = ID_PATTERN.search(_result_text(block))
                if found:
                    jobs[str(block["tool_use_id"])]["task"] = found.group(1)
            # a foreground command moved to the background reports its id the same way
            elif block.get("type") == "tool_result" and "moved to the background" in _result_text(block):
                found = ID_PATTERN.search(_result_text(block))
                if found:
                    jobs[str(block.get("tool_use_id"))] = {"label": "command moved to the background",
                                                           "tool": str(block.get("tool_use_id")),
                                                           "task": found.group(1), "start": index, "started": True,
                                                           "done": False, "time": stamp}
        raw = json.dumps(entry, ensure_ascii=False)
        if "task-notification" in raw:
            for body in DONE_PATTERN.findall(raw):
                task = re.search(r"<task-id>(.*?)</task-id>", body)
                tool = re.search(r"<tool-use-id>(.*?)</tool-use-id>", body)
                status = re.search(r"<status>(.*?)</status>", body)
                if not status:
                    continue
                for job in jobs.values():
                    if (task and task.group(1) == job["task"]) or (tool and tool.group(1) == job["tool"]):
                        job["done"] = True
    return list(jobs.values())


def _turn_start(entries: list[dict[str, Any]]) -> int:
    start = 0
    for index, entry in enumerate(entries):
        if _is_turn_start(entry):
            start = index + 1
    return start


def _is_turn_start(entry: dict[str, Any]) -> bool:
    """A real user prompt, not a `<task-notification>` message."""
    if not _is_prompt(entry):
        return False
    return not any("<task-notification>" in str(b.get("text", "")) for b in _blocks(entry)
                   if isinstance(b, dict) and b.get("type") == "text")


def _recent(stamp: Any) -> bool:
    """True when an ISO 8601 timestamp is under two hours old; unparsable counts as not recent."""
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - when < MAX_AGE
    except Exception:  # noqa: BLE001 - fail open
        return False


def _running(entries: list[dict[str, Any]], this_turn_only: bool, skip_servers: bool = False) -> list[str]:
    start = _turn_start(entries)
    out = []
    for job in _jobs(entries):
        if job["done"] or not job["started"]:
            continue
        if skip_servers and SERVER_PATTERN.search(job.get("command", "")):
            continue
        if job["start"] >= start or (job["task"] and not this_turn_only and _recent(job.get("time"))):
            out.append(job["label"])
    return out


def _load(event: dict[str, Any]) -> list[dict[str, Any]] | None:
    transcript = event.get("transcript_path")
    return _entries(transcript) if isinstance(transcript, str) and transcript else None


def running_background_jobs(event: dict[str, Any]) -> list[str]:
    """Labels of background jobs started in this session with no completion notice. Fails open (empty)."""
    try:
        entries = _load(event)
        return _running(entries, False) if entries is not None else []
    except Exception:  # noqa: BLE001 - the hook must never crash; fail open
        return []


def stop_reason(event: dict[str, Any]) -> str | None:
    """The block reason for a main-session Stop with running background work (servers excepted) from this turn."""
    try:
        if event.get("hook_event_name") != "Stop" or os.environ.get("APEC_WORKER") == "1":
            return None
        if event.get("stop_hook_active"):
            return None
        entries = _load(event)
        if entries is None:
            return None
        running = _running(entries, True, skip_servers=True)
        return f"{STOP_REASON} Still running: {'; '.join(running)}" if running else None
    except Exception:  # noqa: BLE001 - fail open
        return None


def is_heavy(tool_input: dict[str, Any]) -> bool:
    """True for a background run, a simulator/emulator boot, or a build/test run."""
    command = tool_input.get("command")
    if tool_input.get("run_in_background") is True:
        return True
    if not isinstance(command, str):
        return False
    lowered = command.lower()
    if any(marker in lowered for marker in HEAVY_MARKERS):
        return True
    return "xcodebuild" in lowered and any(w in lowered for w in ("test", "build", "-destination"))


def busy_reason(event: dict[str, Any], holder_label: str) -> str | None:
    """The deny reason for a heavy Bash call while another heavy job runs, or None. Fails open."""
    try:
        tool_input = event.get("tool_input")
        tool = event.get("tool_name")
        if tool not in ("Bash", "Agent") or os.environ.get("APEC_WORKER") == "1":
            return None
        if tool == "Bash" and (not isinstance(tool_input, dict) or not is_heavy(tool_input)):
            return None
        label = holder_label or "; ".join(running_background_jobs(event))
        return BUSY_REASON.format(label=label) if label else None
    except Exception:  # noqa: BLE001 - fail open
        return None
