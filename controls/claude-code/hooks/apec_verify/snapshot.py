"""Filesystem snapshot and fingerprinting for change detection."""

import contextlib
import fnmatch
import hashlib
import os
import subprocess
from pathlib import Path

from .types import State

CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})


def generated(name: str) -> bool:
    """A tool-made cache path (`__pycache__/`, `.pyc`, ...): never a change of the user's work."""
    return name.endswith(".pyc") or any(part in CACHE_DIRS for part in name.split("/"))


def _apec(name: str) -> bool:
    """A path in APEC's own `.apec/` folder: never hashed, it can hold gigabytes of task files."""
    return name == ".apec" or name.startswith(".apec/")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=30, check=False)


def fingerprint(root: Path) -> str | None:
    """Hash of HEAD, tracked changes and untracked files outside `.apec/`; None outside a git work tree."""
    if _git(root, "rev-parse", "--is-inside-work-tree").returncode != 0:
        return None
    digest = hashlib.sha256()
    head = _git(root, "rev-parse", "--verify", "-q", "HEAD")
    digest.update(head.stdout)
    digest.update(_git(root, "diff", "--binary", *(["HEAD"] if head.returncode == 0 else [])).stdout)
    digest.update(_git(root, "diff", "--binary", "--cached").stdout)
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout
    for name in filter(None, untracked.split(b"\0")):
        if _apec(os.fsdecode(name)):
            continue
        path = root / os.fsdecode(name)
        digest.update(name)
        if path.is_symlink():
            digest.update(b"symlink\0" + os.fsencode(os.readlink(path)))
        elif path.is_file():
            with contextlib.suppress(OSError):
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def snapshot(root: Path) -> State | None:
    """Hash dirty/untracked Git paths, or a bounded project walk outside Git; `.apec/` is skipped."""
    files: dict[str, str] = {}
    if _git(root, "rev-parse", "--is-inside-work-tree").returncode != 0:
        ignored = {".git", ".hg", ".svn", ".venv", "venv", "node_modules", ".next", "dist", "build", *CACHE_DIRS}
        for folder, dirs, names in os.walk(root, followlinks=False):
            base = Path(folder)
            links = [name for name in dirs if (base / name).is_symlink()]
            for name in links:
                path = base / name
                files[path.relative_to(root).as_posix()] = hashlib.sha256(
                    b"symlink\0" + os.fsencode(os.readlink(path))).hexdigest()
            dirs[:] = sorted(name for name in dirs if name not in ignored and name != ".apec"
                             and name not in links)
            for name in sorted(names):
                path = base / name
                relative = path.relative_to(root).as_posix()
                if _apec(relative):
                    continue
                try:
                    if path.is_symlink():
                        value = b"symlink\0" + os.fsencode(os.readlink(path))
                    elif path.is_file():
                        value = path.read_bytes()
                    else:
                        continue
                    files[relative] = hashlib.sha256(value).hexdigest()
                except OSError:
                    files[relative] = "<unreadable>"
        return {"head": None, "files": files}
    head = _git(root, "rev-parse", "--verify", "-q", "HEAD").stdout.decode().strip()
    entries = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout.split(b"\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        name = os.fsdecode(entry[3:])
        if entry[:1] in (b"R", b"C"):
            original = os.fsdecode(entries[index]) if index < len(entries) else ""
            index += 1  # the original path of a rename or copy
            if original and entry[:1] == b"R" and not generated(original) and not _apec(original):
                files[original] = "<absent>"  # a rename deletes the old path
        if generated(name) or _apec(name):
            continue
        path = root / name
        try:
            if path.is_symlink():
                content = b"symlink\0" + os.fsencode(os.readlink(path))
            else:
                content = path.read_bytes() if path.is_file() else b"<absent>"
            files[name] = hashlib.sha256(content).hexdigest()
        except OSError:
            files[name] = "<unreadable>"
    return {"head": head, "files": files}


_ABSENT = hashlib.sha256(b"<absent>").hexdigest()


def _committed_hash(root: Path, head: str | None, name: str) -> str:
    """Content hash of ``name`` as committed at ``head``, in the snapshot's hash format."""
    if not head:
        return _ABSENT
    entry = _git(root, "ls-tree", "-z", head, "--", name).stdout
    shown = _git(root, "cat-file", "blob", f"{head}:{name}")
    if not entry or shown.returncode != 0:
        return _ABSENT
    prefix = b"symlink\0" if entry.startswith(b"120000") else b""
    return hashlib.sha256(prefix + shown.stdout).hexdigest()


def turn_changes(root: Path, before: State | None) -> list[str]:
    """Paths whose content changed since the turn's baseline snapshot.

    A path that was already modified before the turn and was only committed during it (same
    content) is not a change; a path whose content differs is, committed or not.
    """
    after = snapshot(root)
    if after is None:
        return []
    before = before or {"head": None, "files": {}}
    candidates = set(before["files"]) | set(after["files"])
    if before.get("head") and before["head"] != after["head"]:
        committed = _git(root, "diff", "--name-only", "--no-renames", "-z",
                         before["head"], after["head"] or "HEAD").stdout
        candidates |= {os.fsdecode(name) for name in committed.split(b"\0") if name}

    def content(state: State, name: str) -> str:
        value = state["files"].get(name)
        if value is None:
            return _committed_hash(root, state.get("head"), name)
        return _ABSENT if value == "<absent>" else str(value)

    return sorted(name for name in candidates if content(before, name) != content(after, name))


def in_scope(relative: str, allow: list[str]) -> bool:
    if relative == "PLAN.md":
        return True  # the task list and daily log belong to every change
    for pattern in allow:
        if pattern.endswith("/"):
            if relative == pattern[:-1] or relative.startswith(pattern):
                return True
        elif fnmatch.fnmatchcase(relative, pattern):
            return True
    return False
