"""User-typed scope grant: a prompt that is exactly `apec izin ver <path> ...` adds paths to the scope."""

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .baseline import SCOPE, find_root, load_scope
from .output import emit

COMMAND = re.compile(r"apec[ \t]+izin[ \t]+ver(?:[ \t]+(?P<paths>\S.*))?", re.IGNORECASE)
DRIVE = re.compile(r"^[A-Za-z]:")


def parse(prompt: str) -> list[str] | None:
    """The paths of a prompt that is wholly one grant command, else None."""
    match = COMMAND.fullmatch(prompt.strip())
    if match is None:
        return None
    return (match.group("paths") or "").split()


def normalise(path: str) -> str | None:
    """The scope entry for a granted path, or None when it is not acceptable."""
    while path.startswith("./"):
        path = path[2:]
    if (not path or path.startswith(("/", "\\", "~")) or DRIVE.match(path) or "\\" in path
            or ".." in path or "**" in path):
        return None
    if path.strip("/") == ".apec" or path.startswith(".apec/"):
        return None
    return path


def rejection(paths: list[str]) -> tuple[list[str], str | None]:
    """The entries to add, or a reason naming the first bad path."""
    if not paths:
        return [], "no path was given"
    entries: list[str] = []
    for raw in paths:
        entry = normalise(raw)
        if entry is None:
            return [], (f'"{raw}" is not allowed: use a path relative to the project, without "..", '
                        '"**", a leading "/", or anything inside .apec/')
        entries.append(entry)
    return entries, None


def write_scope(root: Path, added: list[str]) -> None:
    """Append to "allow", keeping other keys, key order and the file's indent; replace atomically."""
    target = root / SCOPE
    text = target.read_text(encoding="utf-8")
    data = json.loads(text)
    data["allow"] = [*data["allow"], *added]
    indent = re.search(r'\n( +|\t)"', text)
    body = json.dumps(data, ensure_ascii=False, indent=indent.group(1) if indent else None)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".scope-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body + ("\n" if text.endswith("\n") else ""))
        os.chmod(temp, target.stat().st_mode & 0o777)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def tell(user: str, agent: str) -> None:
    emit({"systemMessage": user, "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                        "additionalContext": agent}})


def grant(event: dict[str, Any]) -> bool:
    """Handle a grant prompt; True when the prompt was one (granted or refused), so nothing else applies."""
    prompt = event.get("prompt")
    paths = parse(prompt) if isinstance(prompt, str) else None
    if paths is None:
        return False
    root = find_root(event.get("cwd") or os.getcwd())
    if root is None or not (root / SCOPE).is_file():
        tell("APEC: this project has no .apec/scope.json, so nothing was changed.",
             "The user typed an APEC scope grant, but the project has no .apec/scope.json. Nothing was "
             "changed. Tell the user; do not create the file yourself.")
        return True
    entries, reason = rejection(paths)
    try:
        allow = load_scope(root) or []
    except ValueError as error:
        entries, reason = [], f"{error}"
    if reason:
        tell(f"APEC: scope not changed: {reason}.",
             f"The user typed an APEC scope grant, but it was refused ({reason}). .apec/scope.json is "
             "unchanged. Tell the user; do not edit it yourself.")
        return True
    added = [entry for index, entry in enumerate(entries) if entry not in allow and entry not in entries[:index]]
    if added:
        write_scope(root, added)
    done = (f"added to the scope: {', '.join(added)}" if added else "already in the scope, nothing added")
    tell(f"APEC: {done}.",
         f"The user granted scope by typing the APEC command ({done}). .apec/scope.json is updated and "
         "applies now. Continue the work; do not edit .apec/scope.json yourself.")
    return True
