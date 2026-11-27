"""Stop: turn end handling, verification, review gating."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .background_check import stop_reason
from .baseline import (
    CONFIG,
    OUTPUT_TAIL,
    PLAN,
    find_root,
    git_top,
    load_config,
    load_scope,
    map_problems,
    tampered_controls,
)
from .claim_check import PLAN_HEADING, asked_for_tests, last_plan_waits
from .notify import notify
from .output import OUTPUT, emit
from .rules_check import silent_end, style_reason
from .review import GATED_SUBAGENTS, REVIEWER, fail, finish, record_review
from .snapshot import fingerprint, in_scope, turn_changes
from .state import (
    approval_path,
    lock_path,
    read_state,
    remembered_root,
    report_locked_changes,
    state_path,
    turn_lock,
    write_state,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # controls/, shared by every APEC tool
from apec_lock import heavy_lock, holder

HOST_HOOK_TIMEOUT = 900  # seconds; must match the Stop/SubagentStop timeout in install.py HOOKS


def plan_gate_only(event: dict[str, Any], session_id: str, skip_verify: bool) -> None:
    """A git project without `.apec`: only the plan-approval gate works; nothing is verified or blocked."""
    top = git_top(event.get("cwd") or os.getcwd())
    if top is None or skip_verify:
        return
    snap = read_state(state_path(session_id, top)).get("snapshot")
    if snap is not None and turn_changes(top, snap) == [PLAN] and last_plan_waits(top):
        approval = approval_path(session_id)
        approval.parent.mkdir(parents=True, exist_ok=True)
        approval.write_text("plan", encoding="utf-8")


def end_message(cwd: str | Path) -> str:
    """What a passed stop tells the user: the last plan in PLAN.md may be waiting for approval."""
    try:
        text = ((git_top(cwd) or Path(cwd)) / PLAN).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return "APEC: done"
    plans = [match.start() for match in PLAN_HEADING.finditer(text)]
    if plans and re.search(r"^Stage: Plan approval", text[plans[-1]:], re.M):
        return "APEC: waiting for your approval"
    return "APEC: done"


def stop(event: dict[str, Any]) -> None:
    """Run the turn-end checks; notify the user when the main session's stop is not blocked."""
    check_stop(event)
    if (event.get("hook_event_name") == "SubagentStop" or event.get("stop_hook_active")
            or OUTPUT.get("decision") == "block"):
        return
    try:
        notify(end_message(event.get("cwd") or os.getcwd()))
    except Exception:  # noqa: BLE001, S110 - fail open: the stop decision is already made
        pass


def check_stop(event: dict[str, Any]) -> None:
    waiting_reason = stop_reason(event)
    if waiting_reason:
        emit({"decision": "block", "reason": waiting_reason})
        return
    rule_reason = silent_end(event) or style_reason(event)
    if rule_reason:
        emit({"decision": "block", "reason": rule_reason})
        return
    # A worker or coding subagent runs a narrow check; the full verify runs once, in the main session's Stop.
    skip_verify = os.environ.get("APEC_WORKER") == "1" or event.get("hook_event_name") == "SubagentStop"
    if event.get("hook_event_name") == "SubagentStop":
        if event.get("agent_type") == REVIEWER:
            record_review(event)
            return
        if event.get("agent_type") not in GATED_SUBAGENTS:
            return
    if event.get("hook_event_name") != "SubagentStop":
        report_locked_changes(event)
    if turn_lock(event.get("session_id", "")) == "stop":
        return
    session_id = event.get("session_id", "")
    root = find_root(event.get("cwd") or os.getcwd()) or remembered_root(session_id)
    if root is None:
        plan_gate_only(event, session_id, skip_verify)
        return
    path = state_path(session_id, root)
    state = read_state(path)
    tampered = tampered_controls(root, state)
    if tampered:
        fail(path, state, "APEC settings changed during this turn:\n" + "\n".join(f"- {name}" for name in tampered)
             + "\nDo not restore or discard these files automatically; preserve existing user changes and ask the user "
               "to make any requested control change themselves.")
        return
    current = fingerprint(root)
    prompt_digest = state.get("prompt_digest")
    if current is not None and current == state.get("baseline"):
        return  # nothing changed this turn, or this exact tree already passed
    if (current is not None and current == state.get("passed")
            and state.get("passed_prompts") == prompt_digest):
        return
    if (current is not None and state.get("verified") == current
            and state.get("verified_prompts") == state.get("prompt_digest")):
        finish(root, path, state, current, event)  # checks passed in a subagent; review still due
        return
    notices: list[str] = []
    try:
        allow = load_scope(root)
    except ValueError as error:
        allow = None
        notices.append(str(error))
    if allow is not None:
        changed = turn_changes(root, state.get("snapshot"))
        outside = [name for name in changed if not name.startswith(".apec/") and not in_scope(name, allow)]
        asked = state.get("scope_asked")
        new = [name for name in outside if name not in (asked if isinstance(asked, list) else [])]
        if new:
            # Ask once per file: a retry loop cannot decide whether the user wants these changes.
            if notices:
                emit({"systemMessage": "\n".join(notices)})
            state["scope_asked"] = sorted({*(asked if isinstance(asked, list) else []), *new})
            write_state(path, state)
            emit({"decision": "block",
                  "reason": "These files changed outside the approved scope (.apec/scope.json):\n"
                            + "\n".join(f"- {name}" for name in new)
                            + "\nAsk the user once, briefly, whether they may stay. Do not revert them or edit "
                              ".apec/scope.json yourself; this is not asked again for these files this turn."})
            return
    stale = map_problems(root)
    if stale:
        fail(path, state, "The project map is out of date:\n" + "\n".join(f"- {item}" for item in stale)
             + "\nUpdate the \"Where things are\" section to match the code, then finish again.")
        return
    if turn_changes(root, state.get("snapshot")) == [PLAN]:
        # A plan-only turn is not verified or reviewed; the marker is set only when the last plan waits for approval.
        if not skip_verify and last_plan_waits(root):
            approval = approval_path(session_id)
            approval.parent.mkdir(parents=True, exist_ok=True)
            approval.write_text("plan", encoding="utf-8")  # the guard now blocks work until the user approves
        if notices:
            emit({"systemMessage": "\n".join(notices)})
        return
    if skip_verify:
        if notices:
            emit({"systemMessage": "\n".join(notices)})
        return  # nothing is recorded as verified: the main Stop still verifies and reviews
    if not (root / CONFIG).is_file() or not asked_for_tests(event):  # tests run only when the user asks
        if notices:
            emit({"systemMessage": "\n".join(notices)})
        finish(root, path, state, current, event)
        return
    try:
        command, timeout = load_config(root)
    except ValueError as error:
        emit({"systemMessage": "\n".join([*notices, f"APEC verify: {error}"])})
        return
    try:
        wait = float(os.environ.get("APEC_HEAVY_LOCK_WAIT", "480"))
    except ValueError:
        wait = 480.0
    # Lock wait plus the verify run must fit inside the host's hook timeout, or the host kills the hook.
    wait = min(wait, max(0.0, HOST_HOOK_TIMEOUT - timeout - 60))
    with heavy_lock(wait, f"apec verify {root.name}") as held:
        if not held:
            # Not a failure and not a block: the next turn end still sees the change and verifies.
            busy = (f"APEC: verify skipped: another check is running ({holder() or 'unknown'}). "
                    "It runs at the next turn end.")
            emit({"systemMessage": "\n".join([*notices, busy])})
            return
        try:
            # The verify command is the project's own shell command, supplied by the user.
            result = subprocess.run(command, shell=True, cwd=root, capture_output=True,  # noqa: S602
                                    timeout=timeout, stdin=subprocess.DEVNULL, check=False)
            code: int | str = result.returncode
            output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired as error:
            code = "timeout"
            output = ((error.stdout or b"") + (error.stderr or b"")).decode("utf-8", errors="replace")
        except OSError as error:
            code = "error"
            output = f"The verify command could not be started: {error}"
    if notices:
        emit({"systemMessage": "\n".join(notices)})
    if code == 0:
        # The command may have written files (caches, build output); the tree it leaves is the one reviewed.
        finish(root, path, state, fingerprint(root), event)
        return
    fail(path, state, f"Verification `{command}` exited with {code}. Fix the cause and finish again; "
                      f"do not weaken the checks or edit {CONFIG}.\n\nOutput (last {OUTPUT_TAIL} chars):\n"
                      + output[-OUTPUT_TAIL:])


def unlock(event: dict[str, Any]) -> None:
    """PostToolUse ExitPlanMode: the user approved a plan, so this turn may edit files."""
    lock_path(event.get("session_id", "")).unlink(missing_ok=True)
    approval_path(event.get("session_id", "")).unlink(missing_ok=True)
