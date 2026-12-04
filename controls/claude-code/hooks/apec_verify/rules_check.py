"""Written rules enforced in code: no unasked tests, commit/push or system changes, no silent end, reply style.

A PLAN.md approves plain commit and push (no force, delete or discard) unless a plan waits for approval.
An unfinished plan whose tasks name commit/push/kur approves commit, push and discards (not system changes).
So does a Done plan with such tasks that this session's transcript wrote (fixing a check of that plan).
"""

import json
import os
import re
from pathlib import Path
from typing import Any

from .claim_check import (
    PLAN,
    PLAN_HEADING,
    _blocks,
    _entries,
    _is_prompt,
    _last_plan_tasks,
    _last_text,
    asked_for_tests,
    git_top,
    unquoted,
    user_named_tests,
)
from .state import approval_path

TEST_REASON = "Tests run only when the user asks. The user did not ask for tests in this turn; do not run them."
BROAD_REASON = ("Full test suites run only when the user asks for them in their own words. "
                "Run only the tests for the changed code (a file, filter or test name).")
GIT_REASON = "Commit, push and discarding changes need the user's request in this turn; ask first."
SYSTEM_REASON = "System settings change only when the user asks for it in this turn; ask first."
SILENT_REASON = "Reply to the user: say what you did, what is running, or what you need. Never end silently."
TEST_COMMAND = re.compile(
    r"^(?:\w+=\S*\s+)*(?:pytest|py\.test|python3?\s+-m\s+(?:unittest|pytest)|\S*run_all_checks\S*"
    r"|python3?\s+\S*run_all_checks\S*|flutter\s+test|xcodebuild\b.*\btest\b|(?:npm|yarn|pnpm)\s+(?:run\s+)?test\b"
    r"|go\s+test|cargo\s+test|swift\s+test|dotnet\s+test|gradle\s+test|\S*gradlew\s+test|mvn\s+test)\b")
REDIRECT = re.compile(r"\d*>>?\s*&?[^\s&]+|<\s*\S+|&\s*$")
# Runners where only this flag narrows a run.
FILTER_FLAGS = {"dotnet": "--filter", "swift": "--filter", "xcodebuild": "-only-testing", "gradle": "--tests",
                "gradlew": "--tests", "mvn": "-Dtest="}
CARGO_VALUE_FLAGS = ("-p", "--package", "--features", "--target", "-j", "--jobs", "--manifest-path", "--profile")
GIT_COMMAND = re.compile(
    r"^(?:\w+=\S*\s+)*git\s+(?:-C\s+\S+\s+)?(?:commit|push|reset\s+--hard|clean\s+-\S*f|checkout\s+--\s"
    r"|restore\b(?!.*--staged))")
PLAIN_GIT = re.compile(r"^(?:\w+=\S*\s+)*git\s+(?:-C\s+\S+\s+)?(commit|push)(?=\s|$)")
# Force or delete forms of push: long flags, bundled -f/-d, ":branch" (delete) and "+ref" (force) refspecs.
RISKY_PUSH_ARG = re.compile(r"^(?:--force|--delete|--mirror|-[a-zA-Z]*[fd]|:|\+)")
APPROVAL_WORDS = re.compile(r"\b(?:commit|push|merge|release|kur|kurulum|yayınla|yayinla|gönder|gonder)\b", re.I)
GENERIC_WORDS = re.compile(r"\b(?:evet|yap|onay|onaylıyorum)\b", re.I)
ASKED_WORDS = re.compile(r"\b(?:commit|push|merge|release|kur\b|kurul|yayınla|yayinla|gönder|gonder)", re.I)
SYSTEM_COMMAND = re.compile(
    r"^(?:\w+=\S*\s+)*(?:sudo\s+(?:(?:-[ugp]\s+\S+|-\S*)\s+)*(?:\w+=\S*\s+)*)?"
    r"(?P<name>pmset(?!\s+-g)|nvram|csrutil|spctl|kextload|kextunload|tmutil|chflags"
    r"|defaults(?=\s+(?:(?:-currentHost|-host\s+\S+)\s+)?(?:write|delete|import)\b)"
    r"|systemsetup(?=.*\s-set)"
    r"|networksetup(?=.*\s-(?:set|add|remove|create|delete))"
    r"|scutil(?=.*\s--set\b)"
    r"|launchctl(?=\s+(?:load|unload|bootstrap|bootout|enable|disable|kickstart)\b)"
    r"|softwareupdate(?=.*\s(?:-i|--install))"
    r"|diskutil(?=\s+(?:erase|partition|reformat))"
    r"|sysctl(?=.*\s-w\b))(?=\s|$)")
STAGE_LINE = re.compile(r"^Stage:\s*(.*)$", re.M)


def _segments(command: str) -> list[str]:
    return [part.strip() for part in re.split(r"&&|\|\||;|\||\n", command) if part.strip()]


def _broad_test(segment: str) -> bool:
    """True when the segment is a test command that runs a whole suite (no file, filter or test name)."""
    segment = REDIRECT.sub(" ", segment).strip()
    match = TEST_COMMAND.match(segment)
    if match is None:
        return False
    runner = re.sub(r"^(?:\w+=\S*\s+)*", "", match[0])
    rest = segment[match.end():]
    args = rest.split()
    tool = Path(runner.split()[0]).name
    if "run_all_checks" in runner:
        return True
    if runner.endswith("unittest"):
        return "discover" in args or all(arg.startswith("-") for arg in args)
    if runner.endswith(("pytest", "py.test")):
        return not any(arg.startswith("-k") or (not arg.startswith("-") and (".py" in arg or "::" in arg))
                       for arg in args)
    if tool in ("npm", "yarn", "pnpm"):
        return not rest.strip()  # "test:unit" or any further argument is another or a narrowed run
    if tool == "go":
        return "./..." in args
    if tool == "flutter":
        return not any(".dart" in arg for arg in args)
    if tool == "cargo":
        return not any(not arg.startswith("-") and before not in CARGO_VALUE_FLAGS
                       for before, arg in zip(["", *args], args, strict=False))
    flag = FILTER_FLAGS.get(tool)
    return flag is not None and not any(word.startswith(flag) for word in segment.split())


def _latest_prompt(event: dict[str, Any]) -> tuple[str, list[dict[str, Any]]] | None:
    """Text of the latest real user prompt and the transcript entries before it, or None."""
    transcript = event.get("transcript_path")
    entries = _entries(transcript) if isinstance(transcript, str) and transcript else []
    for index in range(len(entries or []) - 1, -1, -1):
        entry = (entries or [])[index]
        if not _is_prompt(entry):
            continue
        text = "\n".join(str(b.get("text", "")) for b in _blocks(entry)
                         if isinstance(b, dict) and b.get("type") == "text")
        if text.lstrip().startswith("<task-notification>"):
            continue
        return text, (entries or [])[:index]
    return None


def _plan_open(cwd: str) -> bool:
    """True when the last "# Plan:" in PLAN.md has no "Stage: Done" line; False when there is no plan."""
    try:
        text = ((git_top(cwd) or Path(cwd)) / PLAN).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False
    starts = [match.start() for match in PLAN_HEADING.finditer(text)]
    if not starts:
        return False
    stage = STAGE_LINE.search(text[starts[-1]:])
    return not (stage and stage.group(1).strip().lower().startswith("done"))


def _plan_heading(cwd: str) -> str:
    """The last "# Plan: <title>" line in PLAN.md, or "" when there is none or it cannot be read."""
    try:
        text = ((git_top(cwd) or Path(cwd)) / PLAN).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""
    starts = [match.start() for match in PLAN_HEADING.finditer(text)]
    return text[starts[-1]:].splitlines()[0].strip() if starts else ""


def _session_wrote(transcript: Any, heading: str) -> bool:
    """True when an assistant tool_use in the transcript has a string input value containing heading."""
    entries = _entries(transcript) if isinstance(transcript, str) and transcript else None
    for entry in entries or []:
        if entry.get("type") != "assistant":
            continue
        for block in _blocks(entry):
            if not (isinstance(block, dict) and block.get("type") == "tool_use"):
                continue
            values = block.get("input")
            if isinstance(values, dict) and any(isinstance(v, str) and heading in v for v in values.values()):
                return True
    return False


def _plain_git(segment: str) -> bool:
    """True for a git commit, or a git push without a force or delete argument."""
    match = PLAIN_GIT.match(segment)
    if match is None:
        return False
    args = segment[match.end():].split()
    return match[1] == "commit" or not any(RISKY_PUSH_ARG.match(arg.strip("\"'")) for arg in args)


def _no_plan_waiting(cwd: str, event: dict[str, Any]) -> bool:
    """True when PLAN.md is readable and no plan waits for the user's approval.

    A plan waits when the session's approval marker exists or the last "Stage:" line starts with "plan approval".
    A "Done" stage does not block, and no "Stage:" line is needed. False when the file cannot be read.
    """
    try:
        text = ((git_top(cwd) or Path(cwd)) / PLAN).read_text(encoding="utf-8")
        if approval_path(event.get("session_id", "")).exists():
            return False
    except (OSError, ValueError):
        return False
    stages = [match.group(1).strip().lower() for match in STAGE_LINE.finditer(text)]
    return not (stages and stages[-1].startswith("plan approval"))


def _plan_approves(cwd: str, event: dict[str, Any], git_parts: list[str]) -> bool:
    """True when the last plan approves these git segments.

    A PLAN.md with no plan waiting (see _no_plan_waiting) allows plain commit and push (see _plain_git)
    whatever its stage or tasks say.
    Anything else needs tasks naming commit/push/release/kur, in a plan that is open, or Done and written here.
    """
    try:
        if all(map(_plain_git, git_parts)) and _no_plan_waiting(cwd, event):
            return True
        if not ASKED_WORDS.search(_last_plan_tasks(cwd)):
            return False
        if _plan_open(cwd):
            return True
        heading = _plan_heading(cwd)
        return bool(heading) and _session_wrote(event.get("transcript_path"), heading)
    except Exception:  # noqa: BLE001 - fail toward deny
        return False


def _approved(text: str, before: list[dict[str, Any]]) -> bool:
    """A specific word approves alone; a generic yes-word only when the last assistant text mentions the action.

    Commit and push are also approved by an unfinished plan that lists them (see command_reason).
    """
    if APPROVAL_WORDS.search(text):
        return True
    return bool(GENERIC_WORDS.search(text) and ASKED_WORDS.search(_last_text(before)))


def command_reason(event: dict[str, Any]) -> str | None:
    """Deny reason for an unasked test run, commit, push, discard or system change in a Bash call. Fails open.

    A full-suite run needs the user's own words and is always denied in a worker; workers skip the other rules.
    """
    try:
        if event.get("tool_name") != "Bash":
            return None
        tool_input = event.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            return None
        parts = _segments(command)
        worker = os.environ.get("APEC_WORKER") == "1"
        if any(_broad_test(part) for part in parts) and (worker or not user_named_tests(event)):
            return BROAD_REASON
        if worker:
            return None
        if any(TEST_COMMAND.match(part) for part in parts) and not asked_for_tests(event):
            return TEST_REASON
        git_parts = [part for part in parts if GIT_COMMAND.match(part)]
        if git_parts:
            prompt = _latest_prompt(event)
            cwd = event.get("cwd") or os.getcwd()
            if (prompt is None or not _approved(*prompt)) and not _plan_approves(cwd, event, git_parts):
                return GIT_REASON
        names = [match["name"] for match in map(SYSTEM_COMMAND.match, parts) if match]
        if names:
            prompt = _latest_prompt(event)
            if prompt is None or (not _approved(*prompt)
                                  and any(name not in prompt[0].lower() for name in names)):
                return SYSTEM_REASON
        return None
    except Exception:  # noqa: BLE001 - fail open
        return None


def _reply(event: dict[str, Any]) -> str | None:
    reply = event.get("last_assistant_message")
    if isinstance(reply, str) and reply.strip():
        return reply
    transcript = event.get("transcript_path")
    entries = _entries(transcript) if isinstance(transcript, str) and transcript else None
    if entries is None:
        return reply if isinstance(reply, str) else None
    return _last_text(entries)


def silent_end(event: dict[str, Any]) -> str | None:
    """Block reason when the final reply is empty or "No response requested". Fails open."""
    try:
        if event.get("hook_event_name") != "Stop" or os.environ.get("APEC_WORKER") == "1":
            return None
        if event.get("stop_hook_active"):
            return None
        text = _reply(event)
        if text is None:
            return None
        return SILENT_REASON if not text.strip() or "no response requested" in text.lower() else None
    except Exception:  # noqa: BLE001 - fail open
        return None


def style_reason(event: dict[str, Any]) -> str | None:
    """Block reason when the reply breaks the user's ~/.apec/reply.json prefix or banned phrases. Fails open."""
    try:
        if event.get("hook_event_name") != "Stop" or os.environ.get("APEC_WORKER") == "1":
            return None
        if event.get("stop_hook_active"):
            return None
        path = Path(os.environ.get("APEC_REPLY_CONFIG") or Path.home() / ".apec" / "reply.json")
        config = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            return None
        text = _reply(event)
        if not text or not text.strip():
            return None
        prefix = config.get("prefix")
        if isinstance(prefix, str) and prefix:
            head = re.sub(r"^[\s#*_>`-]+", "", text)
            if not head.lower().startswith(prefix.lower()):
                return f'Start the reply with "{prefix}".'
        banned = config.get("banned")
        lowered = unquoted(text).lower()
        for phrase in banned if isinstance(banned, list) else []:
            if isinstance(phrase, str) and phrase and phrase.lower() in lowered:
                return f'Do not say "{phrase}".'
        return None
    except Exception:  # noqa: BLE001 - fail open (missing or invalid config included)
        return None
