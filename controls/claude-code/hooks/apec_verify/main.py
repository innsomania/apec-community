#!/usr/bin/env python3
"""Claude Code hooks - main entry point."""

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .baseline import baseline, find_root
from .grant import grant
from .guard import guard
from .notify import notification
from .output import OUTPUT, RUN
from .stop import stop, unlock
from .update import update


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else ""
    RUN["host"] = argv[1] if len(argv) > 1 else "claude"
    try:
        event = json.load(sys.stdin)
    except ValueError:
        event = {}
    if not isinstance(event, dict):
        event = {}

    handler = {"baseline": baseline, "stop": stop, "guard": guard, "unlock": unlock, "update": update,
               "notify": notification}.get(mode)
    if handler is None or RUN["host"] != "claude":
        print(f"usage: {Path(sys.argv[0]).name} baseline|stop|guard|unlock|update|notify [claude]", file=sys.stderr)
        return 1

    # A typed scope grant is applied first, so the control digest taken by baseline() includes it.
    # A grant in a project without APEC controls has nothing else to do.
    if not (mode == "baseline" and grant(event) and find_root(event.get("cwd") or os.getcwd()) is None):
        handler(event)
    if OUTPUT:
        print(json.dumps(OUTPUT, ensure_ascii=False))
    return 0
