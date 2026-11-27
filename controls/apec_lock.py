"""One heavy job at a time on the machine: a shared flock that checks, releases and workers take."""
from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no lock, every job runs
    fcntl = None  # type: ignore[assignment]


def lock_path() -> Path:
    explicit = os.environ.get("APEC_HEAVY_LOCK")
    return Path(explicit) if explicit else Path.home() / ".apec" / "heavy.lock"


def holder() -> str:
    """The label and pid of the job holding the lock, or an empty string.

    A leftover label with no live lock (a killed holder) reads as "".
    """
    path = lock_path()
    try:
        label = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not label or fcntl is None:
        return label
    try:
        stream = open(path, encoding="utf-8")  # noqa: SIM115
    except OSError:
        return ""
    try:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return label  # someone holds the lock
        with contextlib.suppress(OSError):
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        return ""  # nobody holds it: the label is stale
    finally:
        stream.close()


@contextlib.contextmanager
def heavy_lock(wait: float | None, label: str) -> Iterator[bool]:
    """Hold the machine lock. Yields True when held, False when `wait` seconds passed (None = forever)."""
    if fcntl is None:
        yield True
        return
    path = lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(path, "a+", encoding="utf-8")  # noqa: SIM115
    except OSError:
        yield True  # an unusable lock folder must not stop the work
        return
    held = False
    try:
        deadline = None if wait is None else time.monotonic() + wait
        while True:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                time.sleep(1.0 if deadline is None else min(1.0, max(0.05, deadline - time.monotonic())))
        if held:
            stream.seek(0)
            stream.truncate()
            stream.write(f"{label} (pid {os.getpid()})\n")
            stream.flush()
        yield held
    finally:
        if held:
            with contextlib.suppress(OSError):
                stream.seek(0)
                stream.truncate()
            with contextlib.suppress(OSError):
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()
