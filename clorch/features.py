"""Extra Canopy features: transition pings, cost ledger/history, budgets, previews."""
from __future__ import annotations

import json
import subprocess
import time
from datetime import date, timedelta
from pathlib import Path

from clorch.constants import AgentStatus

CFG = Path.home() / ".config" / "clorch"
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
