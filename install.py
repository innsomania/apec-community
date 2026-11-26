#!/usr/bin/env python3
"""Install APEC shared guidance and supported host controls without replacing existing instructions.

Projects never run the development checkout. `release` exports the committed HEAD into
<apec-home>/releases/<commit>, runs every check on a copy, and only then points
<apec-home>/current at it; `install` makes the hooks and the skill link go through `current`;
`tools` builds <apec-home>/tools, a venv with the ruff and mypy
versions pinned in requirements-dev.txt, which `release` uses for its checks when --python is not given."""

import argparse
import contextlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows has no flock; releases there are not locked
    fcntl = None  # type: ignore[assignment]

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE / "controls"))
from apec_lock import heavy_lock  # noqa: E402

CLAUDE_CODE = SOURCE / "controls" / "claude-code"
AGENTS = SOURCE / "md" / "agents"
START = b"\n<!-- apec:begin -->\n"
END = b"<!-- apec:end -->\n"


CLAUDE_TEXT = (
    "For software engineering tasks, use the apec skill "
    "(skills/apec/SKILL.md in this Claude Code configuration directory). "
    "Read its entry point and only the Engineering, Coding, Test, and Security "
    "references relevant to the task. Existing user and project scope, stop, "
    "Git, and environment restrictions continue to apply.\n"
)


PORTABLE_TEXT = (
    "For software engineering tasks, read skills/apec/SKILL.md "
    "relative to this instruction file and only its task-relevant references. "
    "Existing user and project scope, stop, Git, and environment restrictions "
    "continue to apply. Use the current host's available tools; do not assume "
    "APEC hooks or subagents are available.\n"
)


HOSTS: dict[str, dict[str, Any]] = {
    "claude": {"env": "CLAUDE_CONFIG_DIR", "default": Path.home() / ".claude",
               "instructions": "CLAUDE.md", "override": None, "text": CLAUDE_TEXT, "hooks": "settings.json",
               "links": {"skills/apec": "",
                         **{f"agents/{name}.md": f"md/agents/{name}.md" for name in (
                             "apec-brain", "apec-plan", "apec-zone", "apec-traffic-lights",
                             "apec-test", "apec-coding", "apec-reviewer")}}},
    "opencode": {"env": "XDG_CONFIG_HOME", "default": Path.home() / ".config" / "opencode",
                 "instructions": "AGENTS.md", "override": None, "text": PORTABLE_TEXT, "hooks": None,
                 "links": {"skills/apec": ""}},
    "portable": {"env": "", "default": None,
                 "instructions": "AGENTS.md", "override": None, "text": PORTABLE_TEXT, "hooks": None,
                 "links": {"skills/apec": ""}},
}


HOOK_SCRIPT = CLAUDE_CODE / "hooks" / "apec_verify_hook.py"
HOOK_REL = "controls/claude-code/hooks/apec_verify_hook.py"
RELEASE_MARKER = ".apec-release.json"
# Names used before the project was renamed to APEC; install and uninstall remove them.
LEGACY_HOOK = "apex_verify_hook.py"
LEGACY_BEGIN = b"<!-- apex-engineering:begin -->"
LEGACY_END = b"<!-- apex-engineering:end -->\n"
LEGACY_LINKS = ("skills/apex-engineering", "agents/apex-coding.md", "agents/apex-reviewer.md")
TOOLS_DIR = "tools"
REQUIREMENTS = "requirements-dev.txt"
NO_RELEASE = "No APEC release exists in {home}; run `python3 install.py release` first."


def apec_home_path(explicit: str | Path | None = None) -> Path:
    """Where releases live: --apec-home, else APEC_HOME, else ~/.apec."""
    return Path(explicit or os.environ.get("APEC_HOME") or Path.home() / ".apec").expanduser().absolute()


def current_release(apec_home: Path) -> Path | None:
    """The release directory `current` points at, or None when there is none."""
    try:
        target = (apec_home / "current").resolve(strict=True)
    except OSError:
        return None
    return target if (target / "SKILL.md").is_file() else None


def release_commit(apec_home: Path) -> str | None:
    target = current_release(apec_home)
    if target is None:
        return None
    try:
        return str(json.loads((target / RELEASE_MARKER).read_text(encoding="utf-8"))["commit"])
    except (OSError, ValueError, KeyError):
        return target.name
# (event, matcher, mode, timeout) per host.
HOOKS: dict[str, tuple[tuple[str, str | None, str, int], ...]] = {
    "claude": (("UserPromptSubmit", None, "baseline", 60),
               ("Stop", None, "stop", 900),
               ("SubagentStop", None, "stop", 900),
               ("PreToolUse", "Write|Edit|MultiEdit|NotebookEdit|Bash|Agent", "guard", 10),
               ("PostToolUse", "ExitPlanMode", "unlock", 10),
               ("SessionStart", None, "update", 10),
               ("Notification", None, "notify", 10)),
}


def _owned_hook(hook: object) -> bool:
    command = str(hook.get("command", "")) if isinstance(hook, dict) else ""
    return HOOK_SCRIPT.name in command or LEGACY_HOOK in command


def strip_legacy_block(data: bytes) -> bytes:
    """Remove the managed instruction block an install made before the APEC rename, if present once."""
    if data.count(LEGACY_BEGIN) != 1 or data.count(LEGACY_END) != 1:
        return data
    start, end = data.index(LEGACY_BEGIN), data.index(LEGACY_END) + len(LEGACY_END)
    if end <= start:
        return data
    if start > 0 and data[start - 1:start] == b"\n":
        start -= 1
    return data[:start] + data[end:]


def remove_legacy_links(home: Path) -> None:
    """Remove the symlinks an install made before the APEC rename; real files are left alone."""
    for name in LEGACY_LINKS:
        link = home / name
        if link.is_symlink():
            link.unlink()


def merge_hooks(settings: dict[str, Any], install: bool, host: str = "claude",
                apec_home: Path | None = None) -> dict[str, Any]:
    """Return settings with APEC hooks removed, then added back when installing.

    Installed hooks run the script through `<apec-home>/current`, so a new release needs no
    reinstall. Hooks left by an older install (a checkout path) are recognised by the script name
    and replaced."""
    result: dict[str, Any] = json.loads(json.dumps(settings))
    hooks: dict[str, Any] = result.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("The 'hooks' entry is not an object; reconcile it manually.")
    for event in list(hooks):
        groups = []
        for group in hooks[event] if isinstance(hooks[event], list) else []:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                kept = [hook for hook in group["hooks"] if not _owned_hook(hook)]
                if not kept and group["hooks"]:
                    continue
                group = {**group, "hooks": kept}
            groups.append(group)
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if install:
        if apec_home is None:
            raise ValueError("Installing hooks needs the APEC home.")
        script = apec_home / "current" / HOOK_REL
        python = shlex.quote(sys.executable)
        for event, matcher, mode, timeout in HOOKS[host]:
            group = {"hooks": [{"type": "command", "timeout": timeout,
                                "command": f"{python} {shlex.quote(str(script))} {mode} {host}"}]}
            if matcher:
                group = {"matcher": matcher, **group}
            hooks.setdefault(event, []).append(group)
    if hooks:
        result["hooks"] = hooks
    else:
        result.pop("hooks", None)
    return result


def read_settings(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError(f"{path.name} is a symlink; resolve its ownership before installation.")
    if not path.exists():
        return {}
    try:
        settings = json.loads(path.read_text(encoding="utf-8") or "{}")
    except ValueError as error:
        raise ValueError(f"{path} is not valid JSON; fix it before installation: {error}") from error
    if not isinstance(settings, dict):
        raise ValueError(f"{path} must contain a JSON object.")
    return settings


def block(host: str = "claude") -> bytes:
    text: str = HOSTS[host]["text"]
    return START + text.encode() + END


def split_owned(data: bytes, host: str = "claude") -> tuple[bytes, bool]:
    """Return bytes outside our block; reject ambiguous or modified ownership."""
    begin = b"<!-- apec:begin -->"
    end = b"<!-- apec:end -->"
    if begin not in data and end not in data:
        return data, False
    if data.count(begin) != 1 or data.count(end) != 1 or block(host) not in data:
        raise ValueError("APEC instruction block was modified; reconcile it manually.")
    return data.replace(block(host), b"", 1), True


def atomic_write(path: Path, data: bytes) -> None:
    """Publish complete contents only; preserve permissions and clean failed writes."""
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    descriptor, name = tempfile.mkstemp(prefix=".apec-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _legacy_link(link: Path, rel: str) -> bool:
    """True when `link` points into some APEC checkout at `rel`: an install made before releases."""
    if not link.is_symlink():
        return False
    resolved = link.resolve()
    parts = Path(rel).parts
    if parts:
        if resolved.parts[-len(parts):] != parts:
            return False
        root = resolved.parents[len(parts) - 1]
    else:
        root = resolved
    return (root / "install.py").is_file() and (root / "SKILL.md").is_file()


def _point(link: Path, target: str | Path, directory: bool = True) -> None:
    """Create or atomically replace the symlink `link`: build a temporary link, then rename it over."""
    if os.path.lexists(link) and not link.is_symlink():
        raise ValueError(f"{link} is not a symlink; resolve its ownership first.")
    link.parent.mkdir(parents=True, exist_ok=True)
    temporary = link.with_name(f".{link.name}.apec-{os.getpid()}")
    if os.path.lexists(temporary):
        temporary.unlink()
    temporary.symlink_to(target, target_is_directory=directory)
    try:
        os.replace(temporary, link)
    finally:
        if os.path.lexists(temporary):
            temporary.unlink()


def expected_links(spec: dict[str, Any], home: Path, current: Path) -> tuple[dict[Path, Path], dict[Path, str]]:
    """Each link an install makes under `home`, its target through `current`, and its path inside a release."""
    links = {home / name: (current / rel if rel else current) for name, rel in spec["links"].items()}
    rels = {home / name: rel for name, rel in spec["links"].items()}
    return links, rels


def configure(home: str | Path, action: str, host: str = "claude",
              apec_home: str | Path | None = None) -> str:
    spec = HOSTS[host]
    home = Path(home).expanduser().absolute()
    apec = apec_home_path(apec_home)
    current = apec / "current"
    instructions = home / spec["instructions"]
    if instructions.is_symlink():
        raise ValueError(f"{instructions.name} is a symlink; resolve its ownership before installation.")
    original = instructions.read_bytes() if instructions.exists() else b""
    data = strip_legacy_block(original)
    outside, installed_block = split_owned(data, host)
    links, rels = expected_links(spec, home, current)
    owned: dict[Path, bool] = {}
    exact: dict[Path, bool] = {}  # owned and already going through `current`
    for link, target in links.items():
        exact[link] = link.is_symlink() and os.readlink(link) == str(target)
        ours = exact[link] or _legacy_link(link, rels[link])
        if os.path.lexists(link) and not ours:
            raise ValueError(f"Existing file is not owned by this checkout: {link}")
        owned[link] = ours
    settings_path = home / spec["hooks"] if spec["hooks"] else None
    settings = read_settings(settings_path) if settings_path else {}
    hooks_present = settings_path is not None and merge_hooks(settings, False, host) != settings
    hooks_fresh = hooks_present and merge_hooks(settings, True, host, apec) == settings
    override = home / spec["override"] if spec["override"] else None
    override_active = override is not None and override.exists() and override.stat().st_size > 0
    if action == "status":
        state = "linked" if all(exact.values()) else "partial" if any(exact.values()) else "missing"
        hooks = "unsupported" if settings_path is None else (
            "present" if hooks_fresh else "stale" if hooks_present else "missing")
        return (f"host={host}, skill={state}, instructions={'present' if installed_block else 'missing'}"
                + f", hooks={hooks}"
                + (f", override={'present' if override_active else 'absent'}" if override else "")
                + f", release={release_commit(apec) or 'none'}"
                + f", update={update_summary(apec)}")
    if action == "install":
        if override is not None and override_active:
            raise ValueError(f"{override.name} may mask global instructions; reconcile it before installation.")
        if current_release(apec) is None:
            raise ValueError(NO_RELEASE.format(home=apec))
        created = []
        try:
            for link, target in links.items():
                if not exact[link]:
                    _point(link, target, directory=not rels[link])
                    created.append(link)
            if settings_path is not None and merge_hooks(settings, True, host, apec) != settings:
                atomic_write(settings_path, (json.dumps(merge_hooks(settings, True, host, apec), indent=2,
                                                        ensure_ascii=False) + "\n").encode())
            if not installed_block:
                atomic_write(instructions, data + block(host))
            elif data != original:
                atomic_write(instructions, data)
            remove_legacy_links(home)
        except OSError:
            for link in created:
                if link.is_symlink():
                    link.unlink()
            raise
        return f"Installed APEC for {host}: {home}"
    if action == "uninstall":
        if hooks_present and settings_path is not None:
            atomic_write(settings_path, (json.dumps(merge_hooks(settings, False, host), indent=2,
                                                    ensure_ascii=False) + "\n").encode())
        if installed_block or data != original:
            atomic_write(instructions, outside)
        remove_legacy_links(home)
        for path, ours in owned.items():
            if ours:
                path.unlink()
        return f"Removed APEC links and managed instructions for {host}; other content preserved."
    raise ValueError(f"Unknown action: {action}")


# ---- releases: development never touches what projects run ---------------------------------

def _git(source: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(source), *args], capture_output=True, text=True, check=False)


def _release_dirs(apec: Path) -> list[Path]:
    root = apec / "releases"
    return [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")] if root.is_dir() else []


@contextlib.contextmanager
def _locked(apec: Path) -> Iterator[None]:
    apec.mkdir(parents=True, exist_ok=True)
    with open(apec / ".lock", "w", encoding="utf-8") as stream:
        if fcntl is not None:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise ValueError("Another APEC release is running; try again after it ends.") from error
        yield


def _switch(apec: Path, new: str) -> None:
    """Make `current` point at `new` (a path relative to the APEC home)."""
    _point(apec / "current", new)
    legacy = apec / "previous"  # older installs kept a `previous` link; only the current release stays
    if legacy.is_symlink():
        legacy.unlink()


def _prune(apec: Path) -> list[str]:
    """Delete every release folder except the one `current` points at."""
    keep = (apec / "current").resolve()
    removed = []
    for directory in sorted(_release_dirs(apec)):
        if directory.resolve() != keep:
            shutil.rmtree(directory)
            removed.append(directory.name)
    return removed


def tools_python(apec_home: Path) -> Path | None:
    """The python of the <apec-home>/tools venv, or None when that venv does not exist."""
    names = (("Scripts", "python.exe"), ("bin", "python"))
    for folder, name in names:
        candidate = apec_home / TOOLS_DIR / folder / name
        if candidate.is_file():
            return candidate
    return None


def pinned_tools(source: Path = SOURCE) -> list[str]:
    """The ruff and mypy pins from requirements-dev.txt (the one place the versions are set)."""
    lines = (source / REQUIREMENTS).read_text(encoding="utf-8").splitlines()
    pins = [line.strip() for line in lines if line.strip().startswith(("ruff==", "mypy=="))]
    if len(pins) != 2:
        raise ValueError(f"{REQUIREMENTS} must pin both ruff== and mypy==")
    return pins


def make_tools(apec_home: str | Path | None = None, source: Path = SOURCE, out: Any = print) -> int:
    """Create (or rebuild) <apec-home>/tools: a venv holding the pinned ruff and mypy."""
    apec = apec_home_path(apec_home)
    try:
        pins = pinned_tools(source)
    except (OSError, ValueError) as error:
        out(f"APEC tools: {error}", file=sys.stderr)
        return 1
    target = apec / TOOLS_DIR
    apec.mkdir(parents=True, exist_ok=True)
    def run(command: list[str]) -> bool:
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-20:])
            out(f"{tail}\nAPEC tools: `{' '.join(command[:4])}` failed (exit {done.returncode}).", file=sys.stderr)
        return done.returncode == 0

    if not run([sys.executable, "-m", "venv", "--clear", str(target)]):
        return 1
    python = tools_python(apec)
    if python is None:
        out(f"APEC tools: {target} has no python after creating the venv.", file=sys.stderr)
        return 1
    if not run([str(python), "-m", "pip", "install", "--disable-pip-version-check", *pins]):
        return 1
    out(f"Tools ready in {target}: {', '.join(pins)}. `release` uses them when --python is not given.")
    return 0


def export_head(source: Path, destination: Path) -> None:
    """Write the committed HEAD of `source` into `destination` (a new folder); the working tree is never read."""
    destination.mkdir(parents=True)
    archive = subprocess.Popen(["git", "-C", str(source), "archive", "--format=tar", "HEAD"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if archive.stdout is None or archive.stderr is None:
        raise ValueError("git archive did not start")
    try:
        with tarfile.open(fileobj=archive.stdout, mode="r|") as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(destination, filter="data")
            else:  # pragma: no cover - Python before 3.11.4
                tar.extractall(destination)  # noqa: S202
    finally:
        error = archive.stderr.read().decode(errors="replace")
        archive.stdout.close()
        archive.stderr.close()
        code = archive.wait()
    if code != 0:
        raise ValueError(f"git archive failed: {error.strip()}")


class _SkipChecks(Exception):
    """Internal: leave the check block when checks are not requested."""


def _marker_checks(marker: Path) -> Any:
    """The `checks` value of a release marker, or None when it cannot be read."""
    try:
        return json.loads(marker.read_text(encoding="utf-8")).get("checks")
    except (OSError, ValueError, AttributeError):
        return None


def release(apec_home: str | Path | None = None, python: str | None = None, allow_branch: bool = False,
            check_command: Sequence[str] | None = None, source: Path = SOURCE,
            out: Any = print, run_checks: bool = False) -> int:
    """Export the committed HEAD, optionally run every check on an isolated copy, then make it `current`.

    The checks run only when `run_checks` is true (`release --check`); otherwise they are skipped.
    A failed check removes the new release and leaves `current` where it was. After a successful
    switch every other release folder is deleted: only the current release stays."""
    apec = apec_home_path(apec_home)
    head = _git(source, "rev-parse", "HEAD")
    if head.returncode != 0:
        out(f"APEC release: {source} is not a git checkout with a commit; release runs from the "
            "development checkout.", file=sys.stderr)
        return 1
    commit = head.stdout.strip()
    if not allow_branch:
        main = _git(source, "rev-parse", "--verify", "-q", "refs/heads/main").stdout.strip()
        if main != commit:
            out(f"APEC release: HEAD {commit[:12]} is not the tip of main ({main[:12] or 'no main branch'}). "
                "Merge into main and check it out, or pass --allow-branch.", file=sys.stderr)
            return 1
    dirty = len([line for line in _git(source, "status", "--porcelain").stdout.splitlines() if line.strip()])
    if dirty:
        out(f"note: {dirty} uncommitted or untracked change(s) are not in this release; only commit "
            f"{commit[:12]} is.")
    check_env = {**os.environ, "APEC_RELEASE_CHECKS": "1"}
    tools = tools_python(apec) if python is None else None
    if check_command is not None:
        command = list(check_command)
    else:
        command = [python or str(tools or sys.executable), "tests/run_all_checks.py"]
        if tools is not None:  # the tools venv's bin first, so ruff and mypy resolve there
            check_env["PATH"] = str(tools.parent) + os.pathsep + check_env.get("PATH", "")
    try:
        with _locked(apec):
            destination = apec / "releases" / commit
            if (destination / RELEASE_MARKER).is_file() and not (
                    run_checks and _marker_checks(destination / RELEASE_MARKER) == "skipped"):
                out(f"Release {commit[:12]} already passed its checks; using it.")
            else:
                if os.path.lexists(destination):
                    shutil.rmtree(destination)  # an interrupted earlier release never got its marker
                staging = apec / "releases" / f".staging-{commit[:12]}-{os.getpid()}"
                if staging.exists():
                    shutil.rmtree(staging)
                with tempfile.TemporaryDirectory(prefix="apec-release-") as scratch:
                    result = subprocess.CompletedProcess(command, 0, "", "")
                    try:
                        export_head(source, staging)
                        if not run_checks:
                            out("checks skipped (pass --check to run them)")
                            raise _SkipChecks
                        isolated = Path(scratch) / "apec"
                        shutil.copytree(staging, isolated, symlinks=True)
                        # Hooks and tests inside the checks get their own lock file, so they never wait on ours.
                        check_env["APEC_HEAVY_LOCK"] = str(Path(scratch) / "inner-heavy.lock")
                        with heavy_lock(None, f"apec release {commit[:12]}"):
                            result = subprocess.run(command, cwd=isolated, capture_output=True, text=True,
                                                    check=False, env=check_env)
                    except _SkipChecks:
                        pass
                    except (OSError, ValueError, tarfile.TarError) as error:
                        shutil.rmtree(staging, ignore_errors=True)
                        out(f"APEC release: could not prepare {commit[:12]}: {error}", file=sys.stderr)
                        return 1
                if result.returncode != 0:
                    shutil.rmtree(staging, ignore_errors=True)
                    tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-40:])
                    out(f"{tail}\n\nAPEC release: commit {commit[:12]} failed its checks "
                        f"(exit {result.returncode}). It was removed; `current` is unchanged.", file=sys.stderr)
                    return 1
                (staging / RELEASE_MARKER).write_text(json.dumps(
                    {"commit": commit, "time": time.time(), "checks": "passed" if run_checks else "skipped"}, indent=2) + "\n",
                    encoding="utf-8")
                os.replace(staging, destination)
            _switch(apec, f"releases/{commit}")
            removed = _prune(apec)
    except ValueError as error:
        out(f"APEC release: {error}", file=sys.stderr)
        return 1
    out(f"Released {commit[:12]}: {apec / 'current'} now points at it."
        + (f" Removed old release(s): {', '.join(removed)}." if removed else ""))
    return 0


# ---- self-update: a clean clone of origin follows main; only a release that passes its checks is used ----

SOURCE_DIR = "source"
UPDATE_FILE = "update.json"
UPDATE_INTERVAL = 3600.0
GIT_TIMEOUT = 120


def update_summary(apec: Path) -> str:
    """The last recorded update result as one line, or "never"."""
    try:
        data = json.loads((apec / UPDATE_FILE).read_text(encoding="utf-8"))
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(data["time"])))
        return f"{data['result']} at {when}" + (f" ({data['message']})" if data.get("message") else "")
    except (OSError, ValueError, KeyError, TypeError):
        return "never"


def _record_update(apec: Path, commit: str, result: str, message: str = "") -> str:
    try:
        apec.mkdir(parents=True, exist_ok=True)
        (apec / UPDATE_FILE).write_text(json.dumps(
            {"time": time.time(), "commit": commit, "result": result, "message": message}, indent=2) + "\n",
            encoding="utf-8")
    except OSError:
        pass
    return result


def make_source(apec_home: str | Path | None = None, checkout: Path = SOURCE, out: Any = print) -> bool:
    """Clone the checkout's origin into <apec-home>/source when missing; a failure is only a note."""
    apec = apec_home_path(apec_home)
    target = apec / SOURCE_DIR
    if target.exists():
        return True
    url = _git(checkout, "remote", "get-url", "origin").stdout.strip()
    if not url:
        out("note: the checkout has no origin remote; automatic updates stay off.")
        return False
    try:
        apec.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(["git", "clone", "-q", url, str(target)], capture_output=True, text=True,
                              check=False, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        out(f"note: could not clone {url} for automatic updates: {error}")
        return False
    if done.returncode != 0:
        out(f"note: could not clone {url} for automatic updates: {done.stderr.strip()}")
        shutil.rmtree(target, ignore_errors=True)
        return False
    return True


def update(apec_home: str | Path | None = None, force: bool = False, python: str | None = None,
           check_command: Sequence[str] | None = None, out: Any = print) -> str:
    """Fetch origin/main into the APEC-owned clone; release it when it is new. Never raises.

    Unless forced, `current` is switched only when its commit is an ancestor of origin/main (or there is no
    current release), so a newer local release is never rolled back."""
    apec = apec_home_path(apec_home)
    source = apec / SOURCE_DIR
    try:
        if not (source / ".git").exists():
            out(f"APEC update: no clone at {source}; run `install.py install` from a checkout with an origin.")
            return _record_update(apec, "", "no-source", f"{source} is missing")
        if not force:
            try:
                last = float(json.loads((apec / UPDATE_FILE).read_text(encoding="utf-8"))["time"])
            except (OSError, ValueError, KeyError, TypeError):
                last = 0.0
            if 0 <= time.time() - last < UPDATE_INTERVAL:
                out("APEC update: checked less than an hour ago; use --force to check now.")
                return "throttled"
        fetch = subprocess.run(["git", "-C", str(source), "fetch", "-q", "origin", "main"], capture_output=True,
                               text=True, check=False, timeout=GIT_TIMEOUT)
        if fetch.returncode != 0:
            return _record_update(apec, "", "fetch-failed", fetch.stderr.strip()[-300:])
        tip = _git(source, "rev-parse", "--verify", "origin/main").stdout.strip()
        if not tip:
            return _record_update(apec, "", "fetch-failed", "origin/main not found")
        current = release_commit(apec)
        if tip == current:
            out(f"APEC update: {tip[:12]} is already the current release.")
            return _record_update(apec, tip, "up-to-date")
        if not force:
            if current and _git(source, "merge-base", "--is-ancestor", current, tip).returncode != 0:
                out(f"APEC update: current release {current[:12]} is not an ancestor of origin/main "
                    f"{tip[:12]}; keeping it (use --force to switch).")
                return _record_update(apec, tip, "local-newer")
            try:
                previous = json.loads((apec / UPDATE_FILE).read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                previous = {}
            if isinstance(previous, dict) and previous.get("result") == "failed" and previous.get("commit") == tip:
                out(f"APEC update: {tip[:12]} already failed its checks; use --force to retry.")
                return _record_update(apec, tip, "failed", "already failed; waiting for a new commit")
        moved = _git(source, "checkout", "-q", "-f", "-B", "main", "origin/main")
        if moved.returncode != 0:
            return _record_update(apec, tip, "failed", moved.stderr.strip()[-300:])
        messages: list[str] = []
        code = release(apec, python=python, check_command=check_command, source=source,
                       out=lambda text, file=None: messages.append(str(text)))
        if code == 0:
            return _record_update(apec, tip, "released")
        return _record_update(apec, tip, "failed", " ".join(messages).strip()[-300:])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return _record_update(apec, "", "failed", str(error))


# ---- doctor: one run that tells whether APEC is working ------------------------------------

BAD_UPDATES = ("failed", "fetch-failed", "no-source")


def hook_problems(home: Path, host: str, apec: Path) -> list[str]:
    """Fast static check: the hooks are in settings and go through `current`."""
    settings_path = home / str(HOSTS[host]["hooks"])
    fix = "run `python3 install.py install`"
    try:
        settings = read_settings(settings_path)
    except ValueError as error:
        return [f"settings unreadable: {error}"]
    if merge_hooks(settings, True, host, apec) == settings:
        return []
    present = merge_hooks(settings, False, host) != settings
    return [f"hooks are {'stale' if present else 'not registered'} in {settings_path} — {fix}"]


def update_problems(apec: Path) -> list[str]:
    """Fast static check: the last automatic update did not fail."""
    summary = update_summary(apec)
    if summary.split(" ", 1)[0] in BAD_UPDATES:
        return [f"last update: {summary} — run `python3 install.py update --force`"]
    return []


def _smoke(script: Path, host: str) -> list[str]:
    """Run the hook with fake events in a temporary project: a waiting plan must block edits."""
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix="apec-doctor-") as scratch:
        base = Path(scratch)
        project, state = base / "project", base / "state"
        (project / ".apec").mkdir(parents=True)
        (project / ".apec" / "verify.json").write_text(json.dumps({"command": "true", "timeout": 30}))
        (project / "a.txt").write_text("a\n")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=project, capture_output=True, check=True)
        env = {**os.environ, "APEC_HOOK_STATE_DIR": str(state), "HOME": str(base)}
        for name in ("APEC_WORKER", "APEC_RELEASE_CHECKS"):
            env.pop(name, None)

        def run(mode: str, **event: Any) -> tuple[int, Any]:
            event = {"session_id": "doctor", "cwd": str(project), **event}
            done = subprocess.run([sys.executable, str(script), mode, host], input=json.dumps(event),
                                  capture_output=True, text=True, timeout=60, env=env, check=False)
            try:
                out = json.loads(done.stdout) if done.stdout.strip() else None
            except ValueError:
                out = "unparsable"
            return done.returncode, out

        def denied(out: Any) -> bool:
            return isinstance(out, dict) and out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

        code, _ = run("baseline", hook_event_name="UserPromptSubmit", prompt="doctor check")
        if code != 0:
            return [f"hook baseline exited {code} — run the hook by hand to see its error"]
        (project / "PLAN.md").write_text("# Plan\n")
        code, _ = run("stop", hook_event_name="Stop")
        if code != 0:
            problems.append(f"hook stop exited {code}")
        edit = {"hook_event_name": "PreToolUse", "tool_name": "Edit"}
        code, out = run("guard", **edit, tool_input={"file_path": str(project / "src" / "x.py")})
        if code != 0 or not denied(out):
            problems.append("an edit was not blocked while a plan waits for approval — the guard hook is not working")
        code, out = run("guard", **edit, tool_input={"file_path": str(project / "PLAN.md")})
        if code != 0 or denied(out):
            problems.append("editing PLAN.md was blocked while a plan waits — the guard hook is too strict")
    return problems


def doctor(home: str | Path, host: str = "claude", apec_home: str | Path | None = None,
           out: Any = print) -> int:
    """Check that APEC works: links, hooks, release, last update, and the hooks on fake events."""
    home = Path(home).expanduser().absolute()
    apec = apec_home_path(apec_home)
    spec = HOSTS[host]

    def release_check() -> list[str]:
        target = current_release(apec)
        if target is None:
            return [f"no release in {apec} — run `python3 install.py release`"]
        try:
            marker = json.loads((target / RELEASE_MARKER).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [f"release {target.name} has no readable {RELEASE_MARKER} — run `python3 install.py release`"]
        if marker.get("checks") not in ("passed", "skipped"):
            return [f"release {target.name} did not pass its checks — run `python3 install.py release`"]
        return []

    def link_check() -> list[str]:
        links, _ = expected_links(spec, home, apec / "current")
        bad = [link for link, target in links.items() if not (link.is_symlink() and os.readlink(link) == str(target))]
        return [f"{len(bad)} of {len(links)} links are missing or point elsewhere (first: {bad[0]}) "
                "— run `python3 install.py install`"] if bad else []

    def smoke_check() -> list[str]:
        script = apec / "current" / HOOK_REL
        return _smoke(script if script.is_file() else HOOK_SCRIPT, host)

    def github_state() -> tuple[str, list[str]]:
        """(note, problems): is the release in use the tip of GitHub main? Offline is a note, never a problem."""
        source = apec / SOURCE_DIR
        if not source.is_dir():
            return "no update clone; GitHub not checked", []
        url = _git(source, "remote", "get-url", "origin").stdout.strip()
        if not url:
            return "no update clone; GitHub not checked", []
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            result = subprocess.run(["git", "ls-remote", url, "refs/heads/main"], capture_output=True, text=True,
                                    check=False, timeout=10, stdin=subprocess.DEVNULL, env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"could not reach GitHub: {type(error).__name__}", []
        remote = result.stdout.split()[0] if result.returncode == 0 and result.stdout.split() else ""
        if not remote:
            reason = (result.stderr.strip().splitlines() or ["no main branch"])[-1][:120]
            return f"could not reach GitHub: {reason}", []
        used = release_commit(apec) or ""
        if remote == used:
            return f"matches GitHub main {remote[:12]}", []
        return "differs from GitHub main", [
            f"GitHub main is {remote[:12]}, in use {used[:12] or 'none'}; last update: {update_summary(apec)} "
            "— run `python3 ~/.apec/current/install.py update --force`"]

    github_note, github_problems = github_state()
    checks: list[tuple[str, Any]] = [("release passed its checks", release_check),
                                     ("skill and agent links", link_check),
                                     ("hooks registered", lambda: hook_problems(home, host, apec)),
                                     (f"last update ({update_summary(apec)})", lambda: update_problems(apec)),
                                     ("hooks on fake events", smoke_check),
                                     (f"GitHub main ({github_note})", lambda: github_problems)]
    count = 0
    for name, check in checks:
        try:
            problems = check()
        except Exception as error:  # noqa: BLE001 - one broken check must not hide the others
            problems = [f"check crashed: {error}"]
        if problems:
            count += len(problems)
            for problem in problems:
                out(f"problem: {name}: {problem}")
        else:
            out(f"ok: {name}")
    out("APEC doctor: OK" if count == 0 else f"APEC doctor: {count} problem(s)")
    return 0 if count == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "status", "uninstall", "release", "tools", "update", "doctor"),
                        help="doctor: check that links, hooks, release and update work and that the hooks "
                             "block an edit while a plan waits; prints OK or the problems; "
                             "update: fetch main into <apec-home>/source and release it when it is new and "
                             "passes its checks; "
                             "release: check and publish the committed HEAD as the version every project runs; "
                             "tools: create <apec-home>/tools with the pinned ruff and mypy for release")
    parser.add_argument("--host", choices=tuple(HOSTS), default="claude",
                        help="target host (default: claude)")
    parser.add_argument("--claude-home", type=Path,
                        help="Claude Code user directory (default: CLAUDE_CONFIG_DIR or ~/.claude)")
    parser.add_argument("--opencode-home", type=Path,
                        help="OpenCode config directory (default: XDG_CONFIG_HOME/opencode or ~/.config/opencode)")
    parser.add_argument("--portable-home", type=Path,
                        help="explicit directory for portable AGENTS.md and skills; "
                             "host loading must be configured separately")
    parser.add_argument("--apec-home", type=Path,
                        help="where releases live (default: APEC_HOME or ~/.apec)")
    parser.add_argument("--python", help="release: interpreter that runs the checks "
                        "(default: <apec-home>/tools if it exists, else this one)")
    parser.add_argument("--allow-branch", action="store_true",
                        help="release: allow a HEAD that is not the tip of main")
    parser.add_argument("--check", action="store_true", help="release: run the full check suite first")
    parser.add_argument("--force", action="store_true", help="update: check now, ignoring the one-hour throttle")
    args = parser.parse_args()
    if args.action == "update":
        update(args.apec_home, args.force, args.python)
        return 0
    if args.action == "release":
        return release(args.apec_home, args.python, args.allow_branch, run_checks=args.check)
    if args.action == "tools":
        return make_tools(args.apec_home)
    if args.action == "doctor":
        if args.host != "claude":
            parser.error("doctor supports --host claude only")
        return doctor(args.claude_home or Path(os.environ.get(HOSTS["claude"]["env"]) or HOSTS["claude"]["default"]),
                      "claude", args.apec_home)
    if args.host == "portable" and args.portable_home is None:
        parser.error("--host portable requires --portable-home; no host directory is assumed")
    hosts: tuple[str, ...] = (args.host,)
    explicit = {"claude": args.claude_home,
                "opencode": args.opencode_home, "portable": args.portable_home}
    status = 0
    for host in hosts:
        spec = HOSTS[host]
        if explicit[host] is not None:
            home = explicit[host]
        elif host == "opencode":
            home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"
        else:
            home = Path(os.environ.get(spec["env"]) or spec["default"])
        try:
            print(configure(home, args.action, host, args.apec_home))
            if args.action == "install":
                make_source(args.apec_home)
        except (OSError, ValueError) as error:
            print(f"APEC ({host}): {error}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())
