"""Local read-only clones of UI design libraries: sync them from the remotes and report their age."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

REPOS: dict[str, str] = {
    "shadcn-ui": "https://github.com/shadcn-ui/ui.git",
    "base-ui": "https://github.com/mui/base-ui.git",
    "radix-primitives": "https://github.com/radix-ui/primitives.git",
    "emil-skills": "https://github.com/emilkowalski/skills.git",
    "sonner": "https://github.com/emilkowalski/sonner.git",
    "vaul": "https://github.com/emilkowalski/vaul.git",
    "magicui": "https://github.com/magicuidesign/magicui.git",
    "rareui": "https://github.com/Codewithswappy/ShitUI.git",
    "react-aria": "https://github.com/adobe/react-spectrum.git",
    "taste-skill": "https://github.com/Leonxlnx/taste-skill.git",
    "impeccable": "https://github.com/pbakaus/impeccable.git",
    "swiftui-pro": "https://github.com/twostraws/SwiftUI-Agent-Skill.git",
    "react-native-reusables": "https://github.com/founded-labs/react-native-reusables.git",
}
DEFAULT_HOME = "~/Apec Design"
TIMEOUT = 120.0


def git(args: list[str], cwd: Path | None = None) -> str | None:
    """Run git and return its stripped output, or None when it fails or times out."""
    try:
        done = subprocess.run(
            ["git", *args], check=False, cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def commit_date(path: Path) -> str | None:
    """The date (YYYY-MM-DD) of the local HEAD commit, or None when there is no usable clone."""
    if not (path / ".git").exists():  # without this, git would answer for an enclosing repository
        return None
    return git(["log", "-1", "--format=%cs"], path) or None


def age(day: str) -> int:
    return (date.today() - date.fromisoformat(day)).days


def update(path: Path) -> str | None:
    """Move an existing clone to the remote default branch. Returns "updated", "current" or None."""
    if git(["fetch", "--depth", "1", "origin", "HEAD"], path) is None:
        return None
    local = git(["rev-parse", "HEAD"], path)
    fetched = git(["rev-parse", "FETCH_HEAD"], path)
    if local is None or fetched is None:
        return None
    if local == fetched:
        return "current"
    return None if git(["reset", "--hard", "FETCH_HEAD"], path) is None else "updated"


def sync_repo(path: Path, url: str) -> str | None:
    """Clone or update one library. Returns what happened, or None when it could not be done."""
    if (path / ".git").exists():
        return update(path)
    return None if git(["clone", "--depth", "1", url, str(path)]) is None else "cloned"


def sync(home: Path, repos: dict[str, str] = REPOS) -> int:
    """Sync every library. Exit code 0 when each one has a local copy afterwards."""
    home.mkdir(parents=True, exist_ok=True)
    code = 0
    for name, url in repos.items():
        result = sync_repo(home / name, url)
        day = commit_date(home / name)
        if day is None:
            print(f"{name}: missing (offline)", flush=True)
            code = 1
        elif result is None:
            print(f"{name}: offline, local copy from {day} ({age(day)} days old)", flush=True)
        else:
            print(f"{name}: {result} ({day})", flush=True)
    return code


def status(home: Path, repos: dict[str, str] = REPOS) -> int:
    """Report the local copies without using the network. Exit code 0 when all are present."""
    code = 0
    for name in repos:
        day = commit_date(home / name)
        if day is None:
            print(f"{name}: missing")
            code = 1
        else:
            print(f"{name}: {day} ({age(day)} days old)")
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("sync", "status"))
    parser.add_argument("--home", default=DEFAULT_HOME, help=f"library folder (default: {DEFAULT_HOME})")
    options = parser.parse_args(argv)
    home = Path(options.home).expanduser().resolve()
    return sync(home) if options.command == "sync" else status(home)


if __name__ == "__main__":
    sys.exit(main())
