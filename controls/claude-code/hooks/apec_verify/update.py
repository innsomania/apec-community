"""SessionStart: start `install.py update` in the background; never blocks or fails the session."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .output import emit


def update(event: dict[str, Any]) -> None:
    if os.environ.get("APEC_WORKER") == "1" or os.environ.get("APEC_RELEASE_CHECKS") == "1":
        return
    try:
        home = Path(os.environ.get("APEC_HOME") or Path.home() / ".apec").expanduser().absolute()
        installer = Path(__file__).resolve().parents[4] / "install.py"
        if not installer.is_file():
            return
        home.mkdir(parents=True, exist_ok=True)
        with open(home / "update.log", "ab") as log:
            subprocess.Popen([sys.executable, str(installer), "update"], stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, start_new_session=True, close_fds=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    warn(installer, home)


def warn(installer: Path, apec: Path) -> None:
    """Say one line when a hook is not registered or the last update failed; silent otherwise."""
    try:
        spec = importlib.util.spec_from_file_location("apec_install_doctor", installer)
        if spec is None or spec.loader is None:
            return
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
        problems = module.hook_problems(claude, "claude", apec) + module.update_problems(apec)
        if problems:
            emit({"systemMessage": f"APEC: {problems[0]}. Run `python3 {installer} doctor` for the full check."})
    except Exception:  # noqa: BLE001 - a warning must never break the session
        return
