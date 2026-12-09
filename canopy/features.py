"""Extra Canopy features: transition pings, cost ledger/history, budgets, previews."""
from __future__ import annotations

import json
import subprocess
import time
from datetime import date, timedelta
from pathlib import Path

from canopy.constants import AgentStatus

CFG = Path.home() / ".config" / "canopy"
LEDGER = CFG / "ledger.json"
BUDGETS = CFG / "budgets.json"
FINISH_MIN_SECS = 45  # only ping "finished" if it worked at least this long


def _load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def _save(p: Path, data) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))
    except OSError:
        pass


class TransitionPinger:
    """Detects WORKING->IDLE (finished) and ->WAITING_* (needs you) transitions."""

    def __init__(self) -> None:
        self._prev: dict[str, AgentStatus] = {}
        self._since: dict[str, float] = {}

    def update(self, agents) -> list[tuple[object, str, str]]:
        out = []
        now = time.time()
        for a in agents:
            prev = self._prev.get(a.session_id)
            cur = a.status
            if prev is not None and prev != cur:
                if prev == AgentStatus.WORKING and cur == AgentStatus.IDLE:
                    dur = now - self._since.get(a.session_id, now)
                    if dur >= FINISH_MIN_SECS:
                        out.append((a, "finished", f"done after {int(dur // 60)}m{int(dur % 60):02d}s"))
                elif cur in (AgentStatus.WAITING_PERMISSION, AgentStatus.WAITING_ANSWER):
                    what = "permission" if cur == AgentStatus.WAITING_PERMISSION else "an answer"
                    out.append((a, "needs you", f"waiting for {what}"))
            if cur == AgentStatus.WORKING and prev != AgentStatus.WORKING:
                self._since[a.session_id] = now
            self._prev[a.session_id] = cur
        return out


class Ledger:
    """Daily cost per project, built from per-session cost deltas."""

    def __init__(self) -> None:
        d = _load(LEDGER, {})
        self.last: dict[str, float] = d.get("last", {})
        self.days: dict[str, dict[str, float]] = d.get("days", {})
        self._dirty = False

    def add(self, sid: str, project: str, cost: float) -> None:
        prev = self.last.get(sid)
        self.last[sid] = cost
        if prev is None:
            self._dirty = True
            return  # baseline: don't attribute pre-existing spend to today
        delta = cost - prev
        if delta > 0.0001:
            day = self.days.setdefault(date.today().isoformat(), {})
            day[project] = day.get(project, 0.0) + delta
        self._dirty = True

    def flush(self) -> None:
        if self._dirty:
            keep = {(date.today() - timedelta(days=60)).isoformat()}
            self.days = {k: v for k, v in self.days.items() if k >= min(keep)}
            _save(LEDGER, {"last": self.last, "days": self.days})
            self._dirty = False

    def today(self, project: str) -> float:
        return self.days.get(date.today().isoformat(), {}).get(project, 0.0)

    def report(self, n: int = 7) -> list[tuple[str, float, list[tuple[str, float]]]]:
        rows = []
        for i in range(n):
            d = (date.today() - timedelta(days=i)).isoformat()
            projs = sorted(self.days.get(d, {}).items(), key=lambda kv: -kv[1])
            rows.append((d, sum(v for _, v in projs), projs))
        return rows


class Budgets:
    def __init__(self) -> None:
        self.data: dict[str, float] = _load(BUDGETS, {})
        self.alerted: set[tuple[str, str]] = set()

    def set(self, project: str, amount: float | None) -> None:
        if amount is None:
            self.data.pop(project, None)
        else:
            self.data[project] = amount
        _save(BUDGETS, self.data)

    def over(self, ledger: Ledger, projects) -> list[tuple[str, float, float]]:
        out = []
        today = date.today().isoformat()
        for p in set(projects):
            cap = self.data.get(p)
            if cap and ledger.today(p) >= cap and (p, today) not in self.alerted:
                self.alerted.add((p, today))
                out.append((p, ledger.today(p), cap))
        return out


def tmux_preview(agent, lines: int = 8) -> str:
    """Last few non-empty lines of the agent's tmux pane ('' if not tmux)."""
    target = find_pane_id(agent)
    if not target:
        if not agent.tmux_window:
            return ""
        sess = agent.tmux_session or ""
        win = agent.tmux_window_index or agent.tmux_window
        target = f"{sess}:{win}.{agent.tmux_pane or '0'}" if sess else f"{win}.{agent.tmux_pane or '0'}"
    try:
        r = subprocess.run(["tmux", "capture-pane", "-p", "-t", target, "-S", "-40"],
                           capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return ""
    if r.returncode != 0:
        return ""
    rows = [ln.rstrip() for ln in r.stdout.splitlines() if ln.strip()]
    return "\n".join(rows[-lines:])


# ---------------------------------------------------------------------------
# Canopy workspace: one tmux session, dashboard on the left, "stage" on the right
# ---------------------------------------------------------------------------
import os
import shutil
import shlex

WORKSPACE = os.environ.get("CANOPY_SESSION", "canopy")
_PH_TEXT = ("printf '\\n  \\342\\226\\262 Canopy stage\\n\\n  Select an agent and press \\342\\206\\222 to show it here.\\n'; "
            "exec tail -f /dev/null")


def _tm(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)


def workspace_exists() -> bool:
    return bool(shutil.which("tmux")) and _tm("has-session", "-t", WORKSPACE).returncode == 0


def _panes() -> list[dict]:
    r = _tm("list-panes", "-a", "-F",
            "#{pane_id}\t#{pane_tty}\t#{session_name}\t#{window_id}\t#{window_name}\t#{@canopy_ph}\t#{@canopy_dash}")
    rows = []
    for ln in r.stdout.splitlines():
        p = ln.split("\t")
        if len(p) == 7:
            rows.append(dict(id=p[0], tty=p[1], session=p[2], win=p[3], wname=p[4],
                             ph=p[5] == "1", dash=p[6] == "1"))
    return rows


def find_pane_id(agent) -> str:
    """tmux pane id (%N) running this agent ('' if none).

    First looks for a pane started with ``claude --resume <session_id>`` (workspace
    windows), then falls back to matching the process's tty. Both survive pane swaps.
    """
    if not shutil.which("tmux"):
        return ""
    sid = getattr(agent, "session_id", "")
    if sid:
        r = _tm("list-panes", "-a", "-F", "#{pane_id}\t#{pane_start_command}")
        for ln in r.stdout.splitlines():
            pid, _, cmd = ln.partition("\t")
            if sid in cmd:
                return pid
    if not agent.pid:
        return ""
    try:
        r = subprocess.run(["ps", "-p", str(agent.pid), "-o", "tty="],
                           capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    tty = r.stdout.strip()
    if not tty or tty == "??":
        return ""
    tty = tty if tty.startswith("/dev/") else f"/dev/{tty}"
    for p in _panes():
        if p["tty"] == tty:
            return p["id"]
    return ""


def pane_session(pane_id: str) -> str:
    for p in _panes():
        if p["id"] == pane_id:
            return p["session"]
    return ""


def spawn_window(cwd: str, command: str) -> str:
    """Start *command* in a new background window of the workspace. Returns pane id."""
    name = (Path(cwd).name or "claude")[:20]
    r = _tm("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", f"{WORKSPACE}:", "-n", name,
            "-c", cwd, command)
    return r.stdout.strip() if r.returncode == 0 else ""


def _dash_pane(panes) -> dict | None:
    me = os.environ.get("TMUX_PANE", "")
    mine = next((p for p in panes if p["id"] == me and p["dash"]), None)
    return mine or next((p for p in panes if p["dash"] and p["session"] == WORKSPACE), None)


def stage_pane(target: str, panes: list[dict] | None = None) -> bool:
    """Show *target* pane in the stage slot next to the dashboard (one tmux call)."""
    panes = panes or _panes()
    mine = _dash_pane(panes)
    if not mine:
        return False
    me, win = mine["id"], mine["win"]
    ph = next((p for p in panes if p["ph"]), None)
    slot = next((p for p in panes if p["win"] == win and p["id"] != me), None)
    if slot and slot["id"] == target:
        return True
    cmds: list[str] = []
    if slot is None:
        if ph:
            cmds += ["join-pane", "-h", "-d", "-s", ph["id"], "-t", me, "-l", "58%", ";"]
            slot = ph
        else:
            r = _tm("split-window", "-h", "-d", "-P", "-F", "#{pane_id}", "-t", me, "-l", "58%", _PH_TEXT)
            if r.returncode != 0:
                return False
            _tm("set-option", "-p", "-t", r.stdout.strip(), "@canopy_ph", "1")
            ph = slot = dict(id=r.stdout.strip(), ph=True)
    if ph is None:  # no placeholder: swap straight
        cmds += ["swap-pane", "-d", "-s", target, "-t", slot["id"]]
    else:
        if not slot.get("ph"):
            cmds += ["swap-pane", "-d", "-s", slot["id"], "-t", ph["id"], ";"]  # unstage previous
        cmds += ["swap-pane", "-d", "-s", target, "-t", ph["id"]]
    return _tm(*cmds).returncode == 0


def agent_panes(panes: list[dict] | None = None) -> list[str]:
    """Pane ids of workspace agents (not the dashboard or placeholder), in stable order."""
    panes = panes or _panes()
    out = [p for p in panes if p["session"] == WORKSPACE and not p["ph"] and not p["dash"]]
    return [p["id"] for p in sorted(out, key=lambda p: int(p["id"][1:]))]


def stage_cycle(delta: int) -> bool:
    """Show the next/previous agent on the stage."""
    panes = _panes()
    mine = _dash_pane(panes)
    ids = agent_panes(panes)
    if not mine or not ids:
        return False
    slot = next((p for p in panes if p["win"] == mine["win"] and p["id"] != mine["id"]), None)
    cur = ids.index(slot["id"]) if slot and slot["id"] in ids else (-1 if delta > 0 else 0)
    return stage_pane(ids[(cur + delta) % len(ids)], panes)


def focus_dash() -> None:
    mine = _dash_pane(_panes())
    if mine:
        _tm("select-window", "-t", mine["win"], ";", "select-pane", "-t", mine["id"])


def focus_stage() -> bool:
    panes = _panes()
    mine = _dash_pane(panes)
    slot = mine and next((p for p in panes if p["win"] == mine["win"] and p["id"] != mine["id"]), None)
    if slot:
        _tm("select-pane", "-t", slot["id"])
        return True
    return False


def install_keys(exe: str) -> None:
    """Root key bindings (only active inside the workspace session)."""
    guard = "#{==:#{session_name}," + WORKSPACE + "}"
    # Ctrl+Space: toggle between dashboard and stage (thumb + pinky, no fn key)
    _tm("bind-key", "-n", "C-Space", "if-shell", "-F", guard,
        f"if-shell -F '#{{@canopy_dash}}' 'select-pane -R' \"run-shell -b '{exe} stage dash'\"",
        "send-keys C-Space")
    for key, sub in (("F2", "dash"), ("C-\\", "dash"), ("F3", "prev"), ("F4", "next"), ("F5", "stage")):
        _tm("bind-key", "-n", key, "if-shell", "-F", guard,
            f"run-shell -b '{exe} stage {sub}'", f"send-keys {key}" if key.startswith("F") else "send-keys C-\\")


def bootstrap_workspace(inner_cmd: str) -> None:
    """Create (if needed) and attach the canopy workspace session. Does not return."""
    if _tm("has-session", "-t", WORKSPACE).returncode != 0:
        _tm("new-session", "-d", "-s", WORKSPACE, "-n", "dash", f"CANOPY_INNER=1 {inner_cmd}")
        _tm("set-option", "-p", "-t", f"{WORKSPACE}:dash", "@canopy_dash", "1")
        r = _tm("split-window", "-h", "-d", "-P", "-F", "#{pane_id}", "-t", f"{WORKSPACE}:dash",
                "-l", "58%", _PH_TEXT)
        if r.returncode == 0:
            _tm("set-option", "-p", "-t", r.stdout.strip(), "@canopy_ph", "1")
        for opt, val in (("mouse", "on"), ("status-style", "bg=default,fg=colour108"),
                         ("set-titles", "on"), ("set-titles-string", "▲ canopy"),
                         ("pane-border-style", "fg=colour65"), ("pane-active-border-style", "fg=colour179"),
                         ("escape-time", "10")):
            _tm("set-option", "-t", WORKSPACE, opt, val)
    else:
        # session exists: recreate the dashboard pane if it was quit
        out = _tm("list-panes", "-t", f"{WORKSPACE}:dash", "-F", "#{@canopy_dash}").stdout
        if "1" not in out.split():
            r = _tm("split-window", "-h", "-b", "-d", "-P", "-F", "#{pane_id}", "-t", f"{WORKSPACE}:dash",
                    "-l", "42%", f"CANOPY_INNER=1 {inner_cmd}")
            if r.returncode == 0:
                _tm("set-option", "-p", "-t", r.stdout.strip(), "@canopy_dash", "1")
    install_keys(inner_cmd)
    os.execvp("tmux", ["tmux", "attach", "-t", WORKSPACE])
