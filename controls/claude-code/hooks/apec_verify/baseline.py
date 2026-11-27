"""Baseline: turn initialization, project detection, setup offering."""

import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from .classify import classify as classify_mod
from .output import emit
from .review import instructions_path, write_instructions
from .snapshot import fingerprint, snapshot
from .state import approval_path, read_state, root_pointer, set_turn_lock, state_path, write_state

CONFIG = Path(".apec") / "verify.json"
SCOPE = Path(".apec") / "scope.json"
REVIEW = Path(".apec") / "review.json"
REVIEWER = "apec-reviewer"
PLAN = "PLAN.md"
MAX_ATTEMPTS = 3
OUTPUT_TAIL = 4000
STATE_DIR = Path(os.environ.get("APEC_HOOK_STATE_DIR")
                 or Path.home() / ".claude" / "apec-hooks" / "state")
GATED_SUBAGENTS = {"apec-coding"}


MAPS = ("AGENTS.md", "CLAUDE.md")
MAP_SECTION = re.compile(r"^## Where things are\n(.*?)(?=^## |\Z)", re.M | re.S)
MAP_PATH = re.compile(r"`([\w./*-]+/[\w./*-]*|[\w.*-]+\.\w+)`")
MAP_NAME = re.compile(r"`(\w+)\(\)`")



LEGACY_DIR = ".apex"  # the folder name used before the project was renamed to APEC


def migrate_legacy(candidate: Path) -> None:
    """Rename a project's pre-rename `.apex` folder (and its manifest) to `.apec`, once."""
    legacy, current = candidate / LEGACY_DIR, candidate / ".apec"
    if not legacy.is_dir() or legacy.is_symlink() or os.path.lexists(current):
        return
    try:
        legacy.rename(current)
        if (current / "apex.json").is_file() and not (current / "apec.json").exists():
            (current / "apex.json").rename(current / "apec.json")
    except OSError:
        return


def migrate_format(candidate: Path) -> None:
    """Upgrade a project's `.apec` to the current format once; the rule files are never touched."""
    apec = candidate / ".apec"
    if not apec.is_dir() or apec.is_symlink():
        return
    try:
        spec = importlib.util.spec_from_file_location("apec_project",
                                                      Path(__file__).resolve().parents[3] / "apec_project.py")
        if spec is None or spec.loader is None:
            return
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        if tool.read_format(apec) < tool.FORMAT:
            tool.upgrade(str(candidate))
    except Exception:  # noqa: BLE001 - a failed migration must never break the prompt
        return


def find_root(cwd: str | Path) -> Path | None:
    path = Path(cwd).resolve()
    for candidate in (path, *path.parents):
        migrate_legacy(candidate)
        if any((candidate / name).is_file() for name in (CONFIG, SCOPE, REVIEW)):
            return candidate
    return None


def load_scope(root: Path) -> list[str] | None:
    """Allowed patterns, or None when the project has no scope file."""
    if not (root / SCOPE).is_file():
        return None
    try:
        allow = json.loads((root / SCOPE).read_text(encoding="utf-8")).get("allow")
    except (OSError, ValueError, AttributeError) as error:
        raise ValueError(f"{SCOPE} is unreadable: {error}") from error
    if not isinstance(allow, list) or not all(isinstance(item, str) and item for item in allow):
        raise ValueError(f'{SCOPE} needs "allow": a list of path patterns')
    # Reject patterns that could enable path traversal (e.g., "**", "*..*", "..")
    for pattern in allow:
        if "**" in pattern or ".." in pattern:
            raise ValueError(f'{SCOPE} pattern "{pattern}" is not allowed: "**" and ".." are forbidden')
    return allow


def load_config(root: Path) -> tuple[str, float]:
    try:
        config = json.loads((root / CONFIG).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{CONFIG} is unreadable: {error}") from error
    command = config.get("command") if isinstance(config, dict) else None
    if not isinstance(command, str) or not command.strip():
        raise ValueError(f'{CONFIG} needs a non-empty "command"')
    timeout = config.get("timeout", 600)
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError(f'{CONFIG} "timeout" must be a positive number of seconds')
    return command, timeout


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=30, check=False)


def control_digest(root: Path) -> dict[str, str]:
    """Content hash of each APEC settings file; "<absent>" when it does not exist."""
    digest: dict[str, str] = {}
    for name in (CONFIG, SCOPE, REVIEW):
        try:
            digest[name.as_posix()] = hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError:
            digest[name.as_posix()] = "<absent>"
    return digest


def tampered_controls(root: Path, state: dict[str, Any]) -> list[str]:
    """Settings files that differ from the turn's baseline; none when there was no baseline."""
    before = state.get("controls")
    if not isinstance(before, dict):
        return []
    now = control_digest(root)
    return sorted(name for name in now if before.get(name, "<absent>") != now[name])


def map_problems(root: Path) -> list[str]:
    """Paths and functions the project map names that no longer exist."""
    problems: list[str] = []
    for name in MAPS:
        try:
            text = (root / name).read_text(encoding="utf-8")
        except OSError:
            continue
        section = MAP_SECTION.search(text)
        if not section:
            continue
        for target in MAP_PATH.findall(section.group(1)):
            found = any(root.glob(target)) if "*" in target else (root / target).exists()
            if not found:
                problems.append(f"{name}: `{target}` does not exist")
        for function in MAP_NAME.findall(section.group(1)):
            search = _git(root, "grep", "--untracked", "-q", "-w", "-e", function, "--", ".",
                          *(f":!{m}" for m in MAPS))
            if search.returncode == 1:  # 0 is found; anything else means git could not search
                problems.append(f"{name}: `{function}()` is not found in the code")
    return problems


def nearby_controls(cwd: str | Path, depth: int = 2, limit: int = 5) -> list[str]:
    """`.apec` folders below cwd; they do nothing for a session opened in cwd."""
    found: list[str] = []
    frontier = [Path(cwd)]
    for _ in range(depth):
        next_frontier: list[Path] = []
        for folder in frontier:
            try:
                children = sorted(child for child in folder.iterdir() if child.is_dir())
            except OSError:
                continue
            for child in children:
                if child.name.startswith(".") or child.name == "node_modules":
                    continue
                if (child / ".apec").is_dir():
                    found.append(child.relative_to(cwd).as_posix())
                next_frontier.append(child)
        frontier = next_frontier
    return found[:limit]


PROJECT_TOOL = Path(__file__).resolve().parents[3] / "apec_project.py"
RELEASE_MARKER = ".apec-release.json"


def shown_project_tool(tool: Path = PROJECT_TOOL) -> Path:
    """The path to print for the project tool: `<apec-home>/current/...` when running from a release
    (a resolved release path breaks once that release is pruned), else the checkout path unchanged."""
    release = tool.parent.parent
    if release.parent.name == "releases" and (release / RELEASE_MARKER).is_file():
        return release.parent.parent / "current" / tool.relative_to(release)
    return tool


def git_top(cwd: str | Path) -> Path | None:
    """The git work tree's top-level folder that holds cwd, or None outside a git work tree."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True,
                             text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(top.stdout.strip()).resolve() if top.returncode == 0 and top.stdout.strip() else None


def offer_setup(cwd: Path) -> None:
    """Once per git project without `.apec`: ask the agent to offer setup; the user decides."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True,
                             text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != cwd.resolve() or (cwd / ".apec").exists():
        return
    marker = STATE_DIR / "offered" / hashlib.sha256(str(cwd.resolve()).encode()).hexdigest()[:24]
    if marker.exists():
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(cwd.resolve()), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("apec_project", PROJECT_TOOL)
    if spec is None or spec.loader is None:
        return
    tool = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(tool)
        proposal = tool.suggest(str(cwd))
    except (OSError, ValueError, SyntaxError):
        return
    command = ["python3", str(shown_project_tool()), "init", "--root", str(cwd)]
    command += [arg for pattern in proposal["allow"] for arg in ("--allow", pattern)]
    if proposal["verify"]:
        command += ["--verify", proposal["verify"]]
    emit({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": (
        "APEC: this git project has no APEC controls (verify, scope, review). After answering the user's "
        "message, offer them once, in one short paragraph, to enable the controls, showing this proposal "
        f"read from the project's build files ({proposal['kind']}):\n  scope: "
        f"{', '.join(proposal['allow']) or '(none found; ask which folders the work may change)'}\n  verify: "
        f"{proposal['verify'] or '(none found; ask for the command that builds or tests the project)'}\n"
        "Run the setup only after the user agrees, with their corrections:\n  "
        + " ".join(shlex.quote(part) for part in command)
        + "\nIf they decline, do not offer again.")}})


MAX_PROMPTS = 50
MAX_PROMPT_CHARS = 20000
MAX_PROPOSAL_CHARS = 4000
TRANSCRIPT_TAIL_BYTES = 2_000_000
APPROVAL_WORDS = {"yap", "tamam", "evet", "olur", "devam", "onay", "onaylıyorum", "onaylandı", "kabul",
                  "ok", "okay", "yes", "yep", "yeah", "sure", "ahead", "proceed", "approved", "lgtm",
                  "onar", "düzelt", "duzelt", "uygula", "başla", "basla", "et", "dene", "bitir", "optimize"}
STOP_WORDS = {"iptal", "dur", "durdur", "vazgeç", "vazgec", "hayır", "hayir", "yapma", "bekle", "no", "stop",
              "cancel", "wait", "don't", "dont"}
APPROVAL_FILLER = {"dostum", "kardeş", "kardes", "abi", "hadi", "lütfen", "lutfen", "o", "zaman", "şimdi", "simdi",
                   "artık", "artik", "ve", "de", "da", "bu", "şekilde", "sekilde", "hepsini", "hepsi", "plan",
                   "planı", "plani", "ediyorum", "edin", "edelim", "ver", "go", "do", "it", "please", "then", "now",
                   "let's", "lets", "and", "the", "all", "good", "great", "iyi", "güzel", "guzel", "süper", "super"}


def is_short_approval(prompt: str) -> bool:
    """A reply of at most 12 words, without "?", that contains a whole approval word ("yap", "onar", ...),
    no stop or negation word ("iptal", "no", "don't", ...), and every word an approval or filler word."""
    words = [word.strip(".,!?;:\"'()[]-").replace("İ", "i").replace("’", "'").lower() for word in prompt.split()]
    return ("?" not in prompt and 0 < len(words) <= 12 and any(word in APPROVAL_WORDS for word in words)
            and not any(word in STOP_WORDS for word in words)
            and all(word in APPROVAL_WORDS or word in APPROVAL_FILLER for word in words))


def last_assistant_text(transcript_path: object) -> str:
    """Last 4000 characters of the latest assistant text in a JSONL transcript; "" when unreadable."""
    try:
        if not isinstance(transcript_path, str) or not transcript_path:
            return ""
        with open(transcript_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - TRANSCRIPT_TAIL_BYTES))
            raw = handle.read().decode("utf-8", errors="ignore")
        for line in reversed(raw.splitlines()):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            content = message.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "\n".join(item["text"] for item in content if isinstance(item, dict)
                                 and item.get("type") == "text" and isinstance(item.get("text"), str))
            else:
                continue
            if text.strip():
                return text.strip()[-MAX_PROPOSAL_CHARS:]
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return ""


def aligned_proposals(state: dict[str, Any], count: int) -> list[str]:
    """The stored proposals, one per prompt; old states without them (or with a bad shape) get ""."""
    stored = state.get("proposals")
    if not isinstance(stored, list) or not all(isinstance(item, str) for item in stored):
        stored = []
    return ["" for _ in range(count - len(stored))] + stored[-count:] if count else []


def record_prompt(path: Path, state: dict[str, Any], prompt: object, event: dict[str, Any]) -> None:
    """Record the user's prompt and the proposal it answers in the gate state; write the instructions file."""
    if not (isinstance(prompt, str) and prompt.strip()):
        return
    old_digest = state.get("prompt_digest")
    earlier = state.get("prompts", [])
    proposals = aligned_proposals(state, len(earlier))
    proposal = last_assistant_text(event.get("transcript_path")) if is_short_approval(prompt) else ""
    prompts = [*earlier, prompt[:MAX_PROMPT_CHARS]]
    proposals = [*proposals, proposal]
    if len(prompts) > MAX_PROMPTS:
        prompts = prompts[-MAX_PROMPTS:]
        proposals = proposals[-MAX_PROMPTS:]
    state["prompts"] = prompts
    state["proposals"] = proposals
    write_instructions(path, prompts, proposals)
    state["prompt_digest"] = hashlib.sha256("\0".join(prompts).encode()).hexdigest()
    if old_digest != state["prompt_digest"]:
        state.update({"pending_review": None, "review_failed": None,
                      "review_failed_snapshot": None, "review_findings": ""})


def announce_approval(path: Path, approved: bool) -> None:
    """Tell the agent which file is the approval evidence once the user approved the shown plan."""
    if approved:
        emit({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": (
            "APEC: the user approved the shown plan with a short reply, so the approval gate is open. "
            "Name this file as approval evidence when you ask apec-traffic-lights or apec-zone: "
            f"{instructions_path(path)}. It holds the user's own messages, recorded by the hook.")}})


def baseline(event: dict[str, Any]) -> None:
    set_turn_lock(event)
    pending = approval_path(event.get("session_id", ""))
    approved = False
    if pending.exists() and isinstance(event.get("prompt"), str) and is_short_approval(event["prompt"]):
        approved = True
        pending.unlink(missing_ok=True)  # the user approved the plan; any other reply keeps the wait
    cwd = event.get("cwd") or os.getcwd()
    prompt = event.get("prompt")
    if isinstance(prompt, str) and classify_mod(prompt) == "stop":
        return
    root = find_root(cwd)
    session_id = event.get("session_id", "")
    if root is None:
        root_pointer(session_id).unlink(missing_ok=True)
        top = git_top(cwd)
        if top is not None:  # only the plan-approval gate works here; Stop reads this snapshot
            gate_path = state_path(session_id, top)
            gate_state = read_state(gate_path)
            gate_state["snapshot"] = snapshot(top)
            record_prompt(gate_path, gate_state, prompt, event)
            write_state(gate_path, gate_state)
            announce_approval(gate_path, approved)
        misplaced = nearby_controls(cwd)
        if not misplaced:
            offer_setup(Path(cwd))
        # If there are misplaced controls, always warn (regardless of git status)
        # If no misplaced controls, only warn for git projects
        if not misplaced:
            try:
                proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True,
                                      text=True, timeout=10, check=False)
                is_git = (proc.returncode == 0 and Path(proc.stdout.strip()).resolve() == Path(cwd).resolve())
            except (OSError, subprocess.SubprocessError):
                is_git = False
            if not is_git:
                return
        # Check if marker was set (offer already made this session)
        marker = STATE_DIR / "offered" / hashlib.sha256(str(Path(cwd).resolve()).encode()).hexdigest()[:24]
        if marker.exists():
            return
        # Emit warning
        where = ", ".join(f"{name}/.apec" for name in misplaced) if misplaced else f"(none in subdirectories of {cwd})"
        emit({"systemMessage": f"APEC controls are OFF for this session: they exist in {where}, "
                               f"but the session is opened in {cwd}. Nothing is verified, scoped or reviewed.",
              "hookSpecificOutput": {
                  "hookEventName": "UserPromptSubmit",
                  "additionalContext": (
                      "APEC warning: no APEC controls (verification, scope and review are NOT active). "
                      "APEC settings were "
                      f"found in {where}, but they only apply when the session's folder ({cwd}) or a parent "
                      "contains .apec. Tell the user before doing any work, and set the controls up at the "
                      "session folder as the apec skill describes.")}})
        return
    migrate_format(root)
    root_pointer(session_id).parent.mkdir(parents=True, exist_ok=True)
    root_pointer(session_id).write_text(str(root), encoding="utf-8")
    path = state_path(session_id, root)
    state = read_state(path)
    state.update({"baseline": fingerprint(root), "snapshot": snapshot(root), "controls": control_digest(root),
                  "failures": 0, "review_requests": 0, "scope_asked": []})
    record_prompt(path, state, prompt, event)
    write_state(path, state)
    announce_approval(path, approved)
