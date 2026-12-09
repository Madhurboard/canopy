"""Extra clorch features: nicknames, limit forecasts, stuck detection, Warp launch."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

CONFIG_DIR = Path.home() / ".config" / "clorch"
NAMES_PATH = CONFIG_DIR / "names.json"
LIMITS_HISTORY_PATH = CONFIG_DIR / "limits_history.json"

STUCK_SECS = int(os.environ.get("CLORCH_STUCK_SECS", "300"))   # WORKING, no hook event
LOOP_ERRORS = int(os.environ.get("CLORCH_LOOP_ERRORS", "3"))   # new errors ...
LOOP_WINDOW = 180                                              # ... within this many secs
CTX_ALERT_PCT = int(os.environ.get("CLORCH_CTX_ALERT", "80"))


# ---------------------------------------------------------------- nicknames
def load_names() -> dict[str, str]:
    try:
        d = json.loads(NAMES_PATH.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_name(session_id: str, name: str) -> None:
    names = load_names()
    if name:
        names[session_id] = name
    else:
        names.pop(session_id, None)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    NAMES_PATH.write_text(json.dumps(names, indent=2))


# ---------------------------------------------------------------- grouping
def folder_group(cwd: str) -> str:
    """Group label by parent folder, e.g. .../Data_Discovery/Foo -> 'Data_Discovery'."""
    if not cwd:
        return "unknown"
    p = Path(cwd)
    if p == Path.home():
        return "~"
    return p.parent.name or str(p.parent)


# ---------------------------------------------------------------- limit forecast
class LimitsForecast:
    """Tracks rate-limit samples and projects when each window will fill."""

    KEYS = ("five_hour", "seven_day")
    SPAN = {"five_hour": 45 * 60, "seven_day": 24 * 3600}   # slope window (secs)

    def __init__(self) -> None:
        self._s: dict[str, list[tuple[float, float]]] = {k: [] for k in self.KEYS}
        self._last_saved = 0.0
        try:
            raw = json.loads(LIMITS_HISTORY_PATH.read_text())
            cutoff = time.time() - 7 * 86400
            for k in self.KEYS:
                self._s[k] = [(float(t), float(p)) for t, p in raw.get(k, []) if t >= cutoff]
        except (OSError, ValueError, TypeError):
            pass

    def add(self, limits: dict | None) -> None:
        if not limits:
            return
        saved = float(limits.get("_saved", 0) or 0)
        if saved == self._last_saved:
            return
        self._last_saved = saved
        changed = False
        for k in self.KEYS:
            w = limits.get(k)
            if not isinstance(w, dict) or w.get("used_percentage") is None:
                continue
            pct = float(w["used_percentage"])
            s = self._s[k]
            if s and pct < s[-1][1] - 0.5:      # window reset -> drop stale history
                s.clear()
            if not s or pct != s[-1][1] or saved - s[-1][0] > 600:
                s.append((saved or time.time(), pct))
                changed = True
            del s[:-600]
        if changed:
            try:
                CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                LIMITS_HISTORY_PATH.write_text(json.dumps(self._s))
            except OSError:
                pass

    def hours_to_full(self, key: str) -> float | None:
        """Projected hours until 100%, or None if flat/unknown."""
        s = self._s.get(key) or []
        if len(s) < 2:
            return None
        now = s[-1][0]
        pts = [p for p in s if now - p[0] <= self.SPAN[key]]
        if len(pts) < 2:
            pts = s[-2:]
        dt = (pts[-1][0] - pts[0][0]) / 3600
        dp = pts[-1][1] - pts[0][1]
        if dt < 0.05 or dp <= 0:
            return None
        return max(0.0, (100 - pts[-1][1]) / (dp / dt))


def fmt_hours(h: float) -> str:
    mins = int(h * 60)
    d, rem = divmod(mins, 1440)
    hh, mm = divmod(rem, 60)
    if d:
        return f"{d}d{hh}h"
    return f"{hh}h{mm:02d}m" if hh else f"{mm}m"


# ---------------------------------------------------------------- stuck detector
class StuckDetector:
    """Flags WORKING agents that stalled ('STUCK') or are hitting errors repeatedly ('LOOP?')."""

    def __init__(self) -> None:
        self._errs: dict[str, deque] = {}
        self.flags: dict[str, str] = {}

    @staticmethod
    def _age(ts: str) -> float | None:
        try:
            t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return (datetime.now(timezone.utc) - t).total_seconds()
        except (ValueError, TypeError, AttributeError):
            return None

    def update(self, agents) -> list[tuple[object, str, str]]:
        """Set agent.flag on each agent; return [(agent, flag, detail)] for NEW flags."""
        new: list[tuple[object, str, str]] = []
        now = time.monotonic()
        live = set()
        for a in agents:
            sid = a.session_id
            live.add(sid)
            dq = self._errs.setdefault(sid, deque())
            if not dq or dq[-1][1] != a.error_count:
                dq.append((now, a.error_count))
            while dq and now - dq[0][0] > LOOP_WINDOW:
                dq.popleft()
            flag, detail = "", ""
            if a.status.value == "WORKING":
                age = self._age(a.last_event_time)
                if len(dq) > 1 and dq[-1][1] - dq[0][1] >= LOOP_ERRORS:
                    flag = "LOOP?"
                    detail = f"{dq[-1][1] - dq[0][1]} errors in {int(now - dq[0][0])}s (last tool: {a.last_tool or '-'})"
                elif age is not None and age > STUCK_SECS:
                    flag = "STUCK"
                    detail = f"no activity for {int(age // 60)}m (last tool: {a.last_tool or '-'})"
            a.flag = flag
            if flag and self.flags.get(sid) != flag:
                new.append((a, flag, detail))
            if flag:
                self.flags[sid] = flag
            else:
                self.flags.pop(sid, None)
        for sid in set(self._errs) - live:
            self._errs.pop(sid, None)
            self.flags.pop(sid, None)
        return new


# ---------------------------------------------------------------- Warp
def _in_tmux(cwd: str, command: str) -> str:
    """Wrap *command* in its own tmux session so clorch can send keys (/compact) later.

    set-titles passes Claude's tab title through to Warp so tab lookup still works.
    """
    import os
    import random
    if os.environ.get("CLORCH_NO_TMUX") or not shutil.which("tmux"):
        return command
    base = "".join(c if c.isalnum() else "-" for c in Path(cwd).name)[:20] or "claude"
    name = f"cl-{base}-{random.randrange(16**4):04x}"
    return (f"tmux new-session -d -s {name} -c {shlex.quote(cwd)} {shlex.quote(command)} \\; "
            f"set-option -t {name} set-titles on \\; "
            f"set-option -t {name} set-titles-string '#S' \\; "
            f"set-option -t {name} status off \\; attach -t {name}")


def warp_run(cwd: str, command: str, wrap: bool = True) -> str | None:
    """Open a new Warp tab in *cwd* running *command*.

    Returns 'auto' (typed for you), 'paste' (tab opened, command on clipboard) or None.
    """
    if wrap:
        command = _in_tmux(cwd, command)
    full = f"cd {shlex.quote(cwd)} && {command}"
    esc = full.replace("\\", "\\\\").replace('"', '\\"')
    script = (
        'tell application "Warp" to activate\n'
        "delay 0.3\n"
        'tell application "System Events" to tell process "Warp"\n'
        '  keystroke "t" using command down\n'
        "  delay 0.5\n"
        f'  keystroke "{esc}"\n'
        "  key code 36\n"
        "end tell"
    )
    try:
        r = subprocess.run(["osascript", "-e", script], timeout=15, capture_output=True)
        if r.returncode == 0:
            return "auto"
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        subprocess.run(["pbcopy"], input=command, text=True, timeout=5, check=True)
        subprocess.run(["open", f"warp://action/new_tab?path={quote(cwd)}"], timeout=10, check=True)
        return "paste"
    except (OSError, subprocess.SubprocessError):
        return None


def make_worktree(folder: str, branch: str) -> tuple[str | None, str]:
    """Create a git worktree next to *folder*. Returns (new_path | None, message)."""
    repo = Path(folder).expanduser()
    safe = branch.replace("/", "-")
    target = repo.parent / f"{repo.name}-{safe}"
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", str(target), "-b", branch],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)
    if r.returncode != 0:
        # branch may already exist -> try checking it out
        r2 = subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", str(target), branch],
            capture_output=True, text=True, timeout=30,
        )
        if r2.returncode != 0:
            return None, (r2.stderr or r.stderr).strip().splitlines()[-1][:120]
    return str(target), "ok"
