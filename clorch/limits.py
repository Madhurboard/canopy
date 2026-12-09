"""Claude plan rate limits (5-hour / weekly) captured from Claude Code's statusline.

Claude Code pipes JSON (incl. ``rate_limits``) to the configured statusLine
command.  ``clorch limits-setup`` wraps that command with a tiny tap
(``python -m clorch.limits``) that saves ``rate_limits`` to LIMITS_PATH and then
runs the original statusline unchanged.  The dashboard just reads the file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

LIMITS_PATH = Path(os.environ.get("CLORCH_LIMITS_FILE", "/tmp/clorch/limits.json"))


def load_limits() -> dict | None:
    """Return {'five_hour': {...}, 'seven_day': {...}, '_saved': ts} or None."""
    try:
        data = json.loads(LIMITS_PATH.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _tap(argv: list[str]) -> int:
    raw = sys.stdin.read()
    try:
        rl = json.loads(raw).get("rate_limits")
        if isinstance(rl, dict) and rl:
            LIMITS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = LIMITS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps({**rl, "_saved": time.time()}))
            os.replace(tmp, LIMITS_PATH)
    except Exception:
        pass
    if not argv:
        return 0
    try:
        r = subprocess.run(argv, input=raw, text=True, capture_output=True)
        sys.stdout.write(r.stdout)
        return r.returncode
    except OSError:
        return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--":
        args = args[1:]
    sys.exit(_tap(args))
