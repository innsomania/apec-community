"""Mac notifications: tell the user a turn ended or Claude Code needs them. Always fails open."""

import os
import shutil
import subprocess
import sys
from typing import Any

MESSAGE_LIMIT = 80  # characters of the Notification event's message shown to the user


def notify(text: str) -> None:
    """Show a macOS notification titled APEC; do nothing where that is impossible or unwanted."""
    if os.environ.get("APEC_WORKER") == "1" or os.environ.get("APEC_NO_NOTIFY") == "1":
        return
    try:
        osascript = shutil.which("osascript")
        if sys.platform != "darwin" or osascript is None:
            return
        quoted = text.replace("\\", "\\\\").replace('"', '\\"')
        # The text is escaped into one AppleScript string literal; no shell is involved.
        subprocess.run([osascript, "-e", f'display notification "{quoted}" with title "APEC"'],  # noqa: S603
                       capture_output=True, timeout=5, stdin=subprocess.DEVNULL, check=False)
    except Exception:  # noqa: BLE001, S110 - a notification must never change a hook's outcome
        pass


def notification(event: dict[str, Any]) -> None:
    """Notification: Claude Code needs permission or input."""
    message = str(event.get("message") or "")[:MESSAGE_LIMIT]
    notify(f"APEC: needs you — {message}")
