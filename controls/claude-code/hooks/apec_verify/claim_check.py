"""Stop: a reply that states a limit, pause, outage or failure needs a check in the same turn."""

import json
import os
import re
from pathlib import Path
from typing import Any

from .baseline import PLAN, git_top, is_short_approval

CLAIM_WORDS = (
    "limit", "quota", "rate limit", "paused", "outage", "failed", "not working",
    "sınır", "kota", "durdu", "duraklat", "çalışmıyor", "başarısız",
)
QUOTED = re.compile(r'"[^"\n]*"|\u201c[^\u201d]*\u201d|\u00ab[^\u00bb]*\u00bb|`[^`]*`|^[ \t]*>.*$', re.M)


def unquoted(text: str) -> str:
    """The text without quoted spans (double/curly quotes, guillemets, backticks, ">" lines). Fails open."""
    try:
        return QUOTED.sub(" ", text)
    except Exception:  # noqa: BLE001 - never block on a helper error
        return text


REASON = ("Your reply states a limit, pause, outage or failure, but no check ran this turn. "
          "Verify this claim at its source first (logs, state files, a direct probe) and report only what "
          "was verified; otherwise call it unverified.")


def _entries(transcript: str) -> list[dict[str, Any]] | None:
    """Parsed JSONL transcript entries, or None when it cannot be read."""
    try:
        lines = Path(transcript).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _blocks(entry: dict[str, Any]) -> list[Any]:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content if isinstance(content, list) else []


def _is_prompt(entry: dict[str, Any]) -> bool:
    """A real user prompt: text content, not only tool results, a compaction summary or meta."""
    if entry.get("type") != "user" or entry.get("isCompactSummary") or entry.get("isMeta"):
        return False
    return any(isinstance(b, dict) and b.get("type") == "text" for b in _blocks(entry))


def _last_text(entries: list[dict[str, Any]]) -> str:
    for entry in reversed(entries):
        if entry.get("type") == "assistant":
            text = "\n".join(str(b.get("text", "")) for b in _blocks(entry)
                             if isinstance(b, dict) and b.get("type") == "text")
            if text.strip():
                return text
    return ""


def _tool_ran(entries: list[dict[str, Any]]) -> bool:
    start = 0
    for index, entry in enumerate(entries):
        if _is_prompt(entry):
            start = index + 1
    return any(entry.get("type") == "assistant"
               and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in _blocks(entry))
               for entry in entries[start:])


def unverified_claim(event: dict[str, Any]) -> bool:
    """True when the final reply states a limit/pause/outage/failure and no tool ran this turn. Fails open."""
    try:
        if event.get("hook_event_name") != "Stop" or os.environ.get("APEC_WORKER") == "1":
            return False
        if event.get("stop_hook_active"):
            return False
        transcript = event.get("transcript_path")
        entries = _entries(transcript) if isinstance(transcript, str) and transcript else None
        if entries is None:
            return False
        reply = event.get("last_assistant_message")
        text = reply if isinstance(reply, str) and reply else _last_text(entries)
        lowered = unquoted(text).lower()
        if not any(word in lowered for word in CLAIM_WORDS):
            return False
        return not _tool_ran(entries)
    except Exception:  # noqa: BLE001 - the hook must never crash; fail open
        return False


# Word starts, except the "dene" forms, which are whole words ("deneyim", "denetim", "denedim" do not count).
TEST_WORDS = re.compile(r"\b(?:test|verify|doğrula|dogrula|kontrol et|check|(?:dene|deneyin|denesene)\b)", re.I)
ANSWER = re.compile(r'"="(.*?)"(?=[,.\s]|$)', re.S)
PLAN_HEADING = re.compile(r"^# Plan:", re.M)
# Narrower, for text the user did not write: PLAN.md tasks and the assistant text.
PLAN_TEST_WORDS = re.compile(r"\b(?:test|(?:dene|deneyin|denesene)\b)", re.I)
NO_TEST = ("no test", "without test", "test çalıştırma", "not run")
TASKS_PART = re.compile(r"^## Tasks\b(.*?)(?=^## Log\b|\Z)", re.M | re.S)


def _mentions_tests(text: str) -> bool:
    return TEST_WORDS.search(text.lower()) is not None


def _proposes_tests(text: str) -> bool:
    """True when a line has a narrow test word; lines saying tests are not run are skipped."""
    return any(PLAN_TEST_WORDS.search(line) and not any(phrase in line for phrase in NO_TEST)
               for line in text.lower().splitlines())


def _text(blocks: list[Any]) -> str:
    return "\n".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text")


def _answers(entries: list[dict[str, Any]]) -> str:
    """The user's answers (not the questions) in the AskUserQuestion results among these entries."""
    asked: set[str] = set()
    answers: list[str] = []
    for entry in entries:
        for block in _blocks(entry):
            if not isinstance(block, dict):
                continue
            if (entry.get("type") == "assistant" and block.get("type") == "tool_use"
                    and block.get("name") == "AskUserQuestion"):
                asked.add(str(block.get("id")))
            elif (entry.get("type") == "user" and block.get("type") == "tool_result"
                    and not block.get("is_error") and str(block.get("tool_use_id")) in asked):
                content = block.get("content")
                text = content if isinstance(content, str) else _text(content if isinstance(content, list) else [])
                answers.extend(ANSWER.findall(text))
    return "\n".join(answers)


def _last_plan_tasks(cwd: str) -> str:
    """"## Tasks" of the last "# Plan:" in PLAN.md at the git top of cwd (else cwd); "" when there is none."""
    try:
        text = ((git_top(cwd) or Path(cwd)) / PLAN).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""
    starts = [match.start() for match in PLAN_HEADING.finditer(text)]
    tasks = TASKS_PART.search(text[starts[-1]:]) if starts else None
    return tasks.group(1) if tasks else ""


def last_plan_waits(cwd: str | Path) -> bool:
    """True unless the last "# Plan:" in PLAN.md (git top of cwd, else cwd) is at Done, Coding, Check or Review."""
    try:
        text = ((git_top(cwd) or Path(cwd)) / PLAN).read_text(encoding="utf-8")
        starts = [match.start() for match in PLAN_HEADING.finditer(text)]
        stage = re.search(r"^Stage:[ \t]*(.*)$", text[starts[-1]:], re.M) if starts else None
        return not (stage and stage.group(1).strip().lower().startswith(("done", "coding", "check", "review")))
    except Exception:  # noqa: BLE001 - fail open: keep arming the gate
        return True


def _plan_in_progress(cwd: str | Path) -> bool:
    """True when the last "# Plan:" in PLAN.md (git top of cwd, else cwd) is at Coding, Check or Review."""
    try:
        text = ((git_top(cwd) or Path(cwd)) / PLAN).read_text(encoding="utf-8")
        starts = [match.start() for match in PLAN_HEADING.finditer(text)]
        stage = re.search(r"^Stage:[ \t]*(.*)$", text[starts[-1]:], re.M) if starts else None
        return bool(stage and stage.group(1).strip().lower().startswith(("coding", "check", "review")))
    except Exception:  # noqa: BLE001 - fail toward False
        return False


def user_named_tests(event: dict[str, Any]) -> bool:
    """True when the latest real user prompt or a later AskUserQuestion answer has a test word. Fails toward False.

    Stricter than asked_for_tests: short approvals and plan-proposed tests do not count.
    """
    try:
        transcript = event.get("transcript_path")
        entries = _entries(transcript) if isinstance(transcript, str) and transcript else None
        for index in range(len(entries or []) - 1, -1, -1):
            entry = (entries or [])[index]
            if not _is_prompt(entry):
                continue
            text = _text(_blocks(entry))
            if text.lstrip().startswith("<task-notification>"):
                continue
            return _mentions_tests(text) or _mentions_tests(_answers((entries or [])[index + 1:]))
        return False
    except Exception:  # noqa: BLE001 - fail toward not running tests
        return False


def asked_for_tests(event: dict[str, Any]) -> bool:
    """True when the user asks for tests or verification. Fails toward False.

    That is: the latest real user prompt or a later AskUserQuestion answer has a test word, or that prompt is
    a short approval and the last PLAN.md plan's tasks or the assistant text before the prompt proposes one
    (narrower words, negated lines skipped); any other prompt when an in-progress plan's tasks propose one.
    """
    try:
        transcript = event.get("transcript_path")
        entries = _entries(transcript) if isinstance(transcript, str) and transcript else None
        if not entries:
            return False
        for index in range(len(entries) - 1, -1, -1):
            if not _is_prompt(entries[index]):
                continue
            text = _text(_blocks(entries[index]))
            if text.lstrip().startswith("<task-notification>"):
                continue
            if _mentions_tests(text) or _mentions_tests(_answers(entries[index + 1:])):
                return True
            cwd = event.get("cwd") or os.getcwd()
            if not is_short_approval(text):
                return _plan_in_progress(cwd) and _proposes_tests(_last_plan_tasks(cwd))
            return (_proposes_tests(_last_plan_tasks(cwd))
                    or _proposes_tests(_last_text(entries[:index])))
        return False
    except Exception:  # noqa: BLE001 - fail toward not running tests
        return False
