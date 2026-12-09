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


def spawn_window(cwd: str, command: str, env: dict[str, str] | None = None) -> str:
    """Start *command* in a new background window of the workspace. Returns pane id."""
    name = (Path(cwd).name or "claude")[:20]
    args = ["new-window", "-d", "-P", "-F", "#{pane_id}", "-t", f"{WORKSPACE}:", "-n", name, "-c", cwd]
    for k, v in (env or {}).items():
        if v:
            args += ["-e", f"{k}={v}"]
    args.append(command)
    r = _tm(*args)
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


def ensure_workspace_auto_resize() -> None:
    """Keep the workspace session and its windows sized to the active terminal."""
    if not shutil.which("tmux") or _tm("has-session", "-t", WORKSPACE).returncode != 0:
        return
    _tm("set-option", "-t", WORKSPACE, "window-size", "latest")
    _tm("set-window-option", "-t", WORKSPACE, "aggressive-resize", "on")
    # Unset any per-window `window-size manual` lock (which leaves dotted dead space).
    # Note: do NOT call `resize-window -A` afterwards, as tmux flips window-size back to `manual`.
    r = _tm("list-windows", "-t", WORKSPACE, "-F", "#{window_id}\t#{window-size}")
    for ln in r.stdout.splitlines():
        wid, _, wsize = ln.partition("\t")
        if wid and wsize == "manual":
            _tm("set-window-option", "-t", wid, "-u", "window-size")
    # Re-apply automatically whenever the terminal window resizes or reattaches.
    resize_hook = (
        f"set-option -t {WORKSPACE} window-size latest ; "
        f"set-window-option -t {WORKSPACE}:dash -u window-size"
    )
    _tm("set-hook", "-t", WORKSPACE, "client-resized", resize_hook)
    _tm("set-hook", "-t", WORKSPACE, "client-attached", resize_hook)


def detach_workspace_if_dash() -> bool:
    """Detach the Canopy tmux client if running as the workspace dashboard."""
    if not os.environ.get("TMUX") or not shutil.which("tmux"):
        return False
    is_dash = os.environ.get("CANOPY_INNER") == "1"
    if not is_dash:
        r = _tm("display-message", "-p", "#{session_name}\t#{@canopy_dash}")
        is_dash = r.returncode == 0 and r.stdout.strip() == f"{WORKSPACE}\t1"
    if not is_dash:
        return False
    return _tm("detach-client", "-s", WORKSPACE).returncode == 0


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
    ensure_workspace_auto_resize()
    install_keys(inner_cmd)
    os.execvp("tmux", ["tmux", "attach", "-t", WORKSPACE])


# ---------------------------------------------------------------------------
# Git diff stats (cached) & Team Presets
# ---------------------------------------------------------------------------
import re as _re
import time as _time

_GIT_DIFF_CACHE: dict[str, tuple[float, tuple[int, int, list[str]]]] = {}
_GIT_DIFF_TTL = 5.0
_INS_RE = _re.compile(r"(\d+)\s+insertion")
_DEL_RE = _re.compile(r"(\d+)\s+deletion")


def git_diff_summary(cwd: str) -> tuple[int, int, list[str]]:
    """Return ``(insertions, deletions, dirty_files)`` for *cwd* (cached 5s)."""
    if not cwd or not Path(cwd).is_dir():
        return 0, 0, []
    now = _time.monotonic()
    cached = _GIT_DIFF_CACHE.get(cwd)
    if cached and (now - cached[0]) < _GIT_DIFF_TTL:
        return cached[1]

    ins = dels = 0
    files: list[str] = []
    try:
        st = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain"],
            capture_output=True, text=True, timeout=2,
        )
        if st.returncode == 0:
            for ln in st.stdout.splitlines():
                if len(ln) > 3:
                    files.append(ln[3:].strip())
        df = subprocess.run(
            ["git", "-C", cwd, "diff", "--shortstat", "HEAD"],
            capture_output=True, text=True, timeout=2,
        )
        if df.returncode != 0:
            df = subprocess.run(
                ["git", "-C", cwd, "diff", "--shortstat"],
                capture_output=True, text=True, timeout=2,
            )
        if df.returncode == 0 and df.stdout:
            m_i = _INS_RE.search(df.stdout)
            m_d = _DEL_RE.search(df.stdout)
            if m_i:
                ins = int(m_i.group(1))
            if m_d:
                dels = int(m_d.group(1))
    except (OSError, subprocess.SubprocessError):
        pass

    res = (ins, dels, files)
    _GIT_DIFF_CACHE[cwd] = (now, res)
    return res


PRESETS_PATH = Path.home() / ".config" / "canopy" / "presets.yaml"

DEFAULT_PRESETS: dict[str, list[dict]] = {
    "duo": [
        {"agent": "claude", "worktree": True, "name": "claude-wt"},
        {"agent": "copilot", "worktree": True, "name": "copilot-wt"},
    ],
    "trio": [
        {"agent": "claude", "worktree": True, "name": "claude-wt"},
        {"agent": "copilot", "worktree": True, "name": "copilot-wt"},
        {"agent": "antigravity", "worktree": True, "name": "agy-wt"},
    ],
    "pair": [
        {"agent": "claude", "worktree": False},
        {"agent": "copilot", "worktree": False},
    ],
}


def load_presets() -> dict[str, list[dict]]:
    """Load team presets from ``~/.config/canopy/presets.yaml``, merged with defaults."""
    presets = {k: list(v) for k, v in DEFAULT_PRESETS.items()}
    if not PRESETS_PATH.is_file():
        return presets
    try:
        import yaml
        raw = yaml.safe_load(PRESETS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for name, members in raw.items():
                if isinstance(members, list) and members:
                    presets[str(name)] = [m for m in members if isinstance(m, dict)]
    except Exception:
        pass
    return presets


def create_worktree_dir(base_dir: str, suffix: str) -> str:
    """Create a fresh git worktree under ``../<repo>-<suffix>`` if *base_dir* is a git repo.

    Returns the worktree path, or *base_dir* if not a git repo / creation fails.
    """
    base = Path(base_dir)
    if not base.is_dir():
        return base_dir
    try:
        r = subprocess.run(
            ["git", "-C", str(base), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=3,
        )
        if r.returncode != 0:
            return base_dir
        root = Path(r.stdout.strip())
        safe = _re.sub(r"[^a-zA-Z0-9_-]", "-", suffix)[:24] or "wt"
        stamp = _time.strftime("%H%M%S")
        branch = f"canopy/{safe}-{stamp}"
        wt_path = root.parent / f"{root.name}-{safe}-{stamp}"
        add = subprocess.run(
            ["git", "-C", str(root), "worktree", "add", "-b", branch, str(wt_path)],
            capture_output=True, text=True, timeout=10,
        )
        if add.returncode == 0 and wt_path.is_dir():
            return str(wt_path)
    except (OSError, subprocess.SubprocessError):
        pass
    return base_dir


def spawn_preset(name: str, base_dir: str) -> tuple[bool, str]:
    """Spawn all agents in preset *name* inside *base_dir*."""
    from canopy.agents import kind, launch_command
    from canopy.collab import init_dir

    presets = load_presets()
    members = presets.get(name)
    if not members:
        return False, f"Unknown preset: {name}"
    base = Path(base_dir).expanduser().resolve()
    if not base.is_dir():
        return False, f"Not a directory: {base_dir}"

    # Ensure collab instructions are present so the team can coordinate
    init_dir(base)

    started: list[str] = []
    skipped: list[str] = []
    in_ws = workspace_exists()
    for idx, member in enumerate(members):
        key = str(member.get("agent", "claude")).lower()
        cmd = launch_command(key)
        if not cmd:
            skipped.append(kind(key).label)
            continue
        target_dir = str(base)
        if member.get("worktree"):
            wt_label = str(member.get("name") or f"{key}-{idx + 1}")
            target_dir = create_worktree_dir(str(base), wt_label)
        if in_ws:
            pane = spawn_window(target_dir, cmd)
            if pane:
                started.append(f"{kind(key).label} ({Path(target_dir).name})")
                if idx == 0:
                    stage_pane(pane)
            else:
                skipped.append(kind(key).label)
        else:
            try:
                from canopy.extras import _in_tmux
                from canopy.terminal.detect import get_backend
                if get_backend().open_tab(f"cd {shlex.quote(target_dir)} && {_in_tmux(target_dir, cmd)}"):
                    started.append(f"{kind(key).label} ({Path(target_dir).name})")
                else:
                    skipped.append(kind(key).label)
            except Exception:
                skipped.append(kind(key).label)

    if not started:
        return False, f"Could not start any agents (skipped: {', '.join(skipped)})"
    msg = f"Preset '{name}': started {len(started)} ({', '.join(started)})"
    if skipped:
        msg += f"; skipped: {', '.join(skipped)}"
    return True, msg
