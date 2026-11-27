"""Guard: pre-tool-use edit/refusal logic."""

import os
import shlex
from pathlib import Path
from typing import Any

from .background_check import busy_reason
from .baseline import find_root, load_scope
from .classify import LOCK_REASONS
from .output import emit
from .rules_check import command_reason
from .snapshot import in_scope
from .state import approval_path, turn_lock

CONFIG = Path(".apec") / "verify.json"
SCOPE = Path(".apec") / "scope.json"
REVIEW = Path(".apec") / "review.json"
WAITING = ("The plan is waiting for the user's approval. Run nothing and edit only PLAN.md until the user "
           "approves; end the turn now.")
READ_ONLY = {"ls", "cat", "head", "tail", "wc", "pwd", "grep", "rg", "find", "echo", "cd"}
GIT_READ_ONLY = {"status", "diff", "log", "show", "branch", "rev-parse"}
GIT_BRANCH_FLAGS = {"-a", "-r", "-v", "-vv", "-l", "--list", "--show-current", "--all", "--remotes"}
WRITING_FLAGS = {"-exec", "-execdir", "-delete", "-ok", "-okdir", "-fprint", "-fprintf", "-fls", "--pre"}


def edit_targets(tool_input: dict[str, Any]) -> list[str]:
    """The file an edit tool call writes (file_path or notebook_path)."""
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    return [target] if isinstance(target, str) else []


def claude_own_file(path: Path) -> bool:
    """Claude Code's plan and memory files, which live outside every project."""
    claude = (Path.home() / ".claude").resolve()
    try:
        parts = path.relative_to(claude).parts
    except ValueError:
        return False
    return (len(parts) >= 2 and parts[0] == "plans") or (
        len(parts) >= 4 and parts[0] == "projects" and parts[2] == "memory")


def refusal(event: dict[str, Any], cwd: Path, target: str) -> str | None:
    """Why the edit of one file is refused, or None when it may go ahead."""
    path = Path(target) if Path(target).is_absolute() else cwd / target
    path = path.resolve()
    lock = turn_lock(event.get("session_id", ""))
    if lock and not claude_own_file(path):
        return f"File edits are blocked for this turn. {LOCK_REASONS[lock]}"
    if path.parts[-2:] in (CONFIG.parts, SCOPE.parts, REVIEW.parts):
        return f"{path.parts[-2]}/{path.name} holds the user's APEC rules; only the user changes it."
    root = find_root(cwd)
    if root is None:
        return None
    try:
        allow = load_scope(root)
    except ValueError as error:
        return f"{error}. Ask the user to fix it before editing files."
    if allow is None:
        return None
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError:
        if claude_own_file(path):
            return None
        return f"{path} is outside the project; the approved scope covers only {root}. Ask the user."
    if not in_scope(relative, allow):
        return (f"{relative} is outside the approved scope (.apec/scope.json allows: {', '.join(allow)}). "
                "Do not work around this; ask the user whether this file may be changed.")
    return None


def read_only_sed(args: list[str]) -> bool:
    """True for sed with -n, no other flags than -E, -r and -e, and no w or W in any script."""
    quiet = False
    scripts: list[str] = []
    operands: list[str] = []
    words = iter(args)
    for word in words:
        if len(word) < 2 or not word.startswith("-"):
            operands.append(word)
            continue
        flags, has_script, script = word[1:].partition("e")
        if set(flags) - set("nEr"):  # -i, --in-place, -f and every unknown flag
            return False
        quiet = quiet or "n" in flags
        if has_script:
            scripts.append(script or next(words, ""))
    if not scripts:
        scripts = operands[:1]
    return quiet and not any("w" in script or "W" in script for script in scripts)


def read_only_command(command: str) -> bool:
    """True when every part of a shell command only reads (cd, ls, cat, grep, sed -n, git status, ...).

    Operators inside quotes do not split the command."""
    if ">" in command or "$(" in command or "`" in command:
        return False
    parts: list[list[str]] = []
    for line in command.split("\n"):
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            tokens = list(lexer)
        except ValueError:
            return False
        part: list[str] = []
        for token in tokens:
            if token in ("&&", "||", ";", "|", "&"):
                parts.append(part)
                part = []
            elif token and all(char in lexer.punctuation_chars for char in token):
                return False  # subshells and redirections are not read-only
            else:
                part.append(token)
        parts.append(part)
    for words in parts:
        if not words:
            continue
        name, rest = words[0], words[1:]
        if any(word in WRITING_FLAGS or word.startswith("--output") for word in rest):
            return False
        if name == "git":
            if not rest or rest[0] not in GIT_READ_ONLY:
                return False
            if rest[0] == "branch" and any(word not in GIT_BRANCH_FLAGS for word in rest[1:]):
                return False
        elif name == "sed":
            if not read_only_sed(rest):
                return False
        elif name not in READ_ONLY:
            return False
    return True


def waiting_refusal(event: dict[str, Any], cwd: Path, tool_input: dict[str, Any]) -> str | None:
    """Why a tool call is refused while the user has not approved the shown plan, or None."""
    if event.get("tool_name") == "Bash":
        command = tool_input.get("command")
        return None if isinstance(command, str) and read_only_command(command) else WAITING
    root = (find_root(cwd) or cwd).resolve()
    for target in edit_targets(tool_input):
        path = Path(target) if Path(target).is_absolute() else cwd / target
        path = path.resolve()
        if path == root / "PLAN.md" or path.is_relative_to(root / ".apec" / "tasks") or claude_own_file(path):
            continue
        return WAITING
    return None


def _lock_holder() -> str:
    """The heavy-lock holder label, or empty; fails open."""
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # controls/, shared by every APEC tool
        from apec_lock import holder  # type: ignore[import-not-found]
        return str(holder())
    except Exception:  # noqa: BLE001
        return ""


def guard(event: dict[str, Any]) -> None:
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    if event.get("tool_name") == "Agent":  # not an edit: only one heavy job at a time
        busy = busy_reason(event, _lock_holder())
        if busy:
            deny(busy)
        return
    if approval_path(event.get("session_id", "")).exists():
        reason = waiting_refusal(event, Path(event.get("cwd") or os.getcwd()), tool_input)
        if reason:
            deny(reason)
            return
    elif event.get("tool_name") == "Bash":
        busy = busy_reason(event, _lock_holder()) or command_reason(event)
        if busy:
            deny(busy)
        return  # no plan is waiting: shell calls pass untouched
    targets = edit_targets(tool_input)
    cwd = Path(event.get("cwd") or os.getcwd())
    for target in targets:
        reason = refusal(event, cwd, target)
        if reason:
            deny(reason)
            return


def deny(reason: str) -> None:
    emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                 "permissionDecisionReason": reason}})
