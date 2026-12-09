"""Remember sessions across dashboard / tmux / machine restarts.

Live state files live in /tmp and vanish when an agent exits, its process dies, the
workspace is torn down or the machine reboots. The registry keeps a small record of every
session the dashboard has seen so they can be listed as ``END`` rows and resumed with
``→`` (each agent knows how to resume by id, see ``AgentState.resume_command``).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from clorch.state.models import AgentState
from clorch.constants import AgentStatus

REGISTRY_PATH = Path(os.environ.get(
    "CLORCH_REGISTRY", str(Path.home() / ".config" / "clorch" / "sessions.json")))
MAX_AGE_DAYS = int(os.environ.get("CANOPY_REMEMBER_DAYS", "14"))
MAX_ENDED = 40
_WRITE_EVERY = 10.0  # seconds; last_seen is only refreshed this often

_FIELDS = ("agent", "cwd", "project_name", "session_name", "model", "git_branch", "started_at")


def _load() -> dict[str, dict]:
    try:
        data = json.loads(REGISTRY_PATH.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, dict]) -> None:
    try:
        REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = REGISTRY_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, REGISTRY_PATH)
    except OSError:
        pass


class SessionRegistry:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._data = _load()
        self._last_write = 0.0
        self._dirty = False

    def remember(self, agents: list[AgentState]) -> None:
        """Record live sessions. Cheap to call every poll; writes are throttled."""
        now = time.time()
        for a in agents:
            if not a.session_id or not a.cwd:
                continue
            rec = {
                "agent": a.agent,
                "cwd": a.cwd,
                "project_name": a.orig_name or a.project_name,
                "session_name": a.session_name or self._data.get(a.session_id, {}).get("session_name", ""),
                "model": a.model if a.model != "unknown" else "",
                "git_branch": a.git_branch,
                "started_at": a.started_at,
            }
            old = self._data.get(a.session_id)
            if old is None or any(old.get(k) != rec[k] for k in _FIELDS):
                self._data[a.session_id] = {**rec, "last_seen": now}
                self._dirty = True
            else:
                old["last_seen"] = now  # in memory; flushed with the next throttled write
        if (self._dirty or now - self._last_write > _WRITE_EVERY) and now - self._last_write >= 2.0:
            self._flush(now)

    def _flush(self, now: float) -> None:
        cutoff = now - MAX_AGE_DAYS * 86400
        self._data = {k: v for k, v in self._data.items() if v.get("last_seen", 0) >= cutoff}
        _save(self._data)
        self._last_write = now
        self._dirty = False

    def ended(self, live_ids: set[str]) -> list[AgentState]:
        """Remembered sessions that are not running now, newest first, as AgentStates."""
        rows = sorted(
            ((sid, r) for sid, r in self._data.items() if sid not in live_ids),
            key=lambda kv: kv[1].get("last_seen", 0), reverse=True,
        )[:MAX_ENDED]
        out: list[AgentState] = []
        for sid, r in rows:
            out.append(AgentState(
                session_id=sid,
                status=AgentStatus.IDLE,
                cwd=r.get("cwd", ""),
                project_name=r.get("project_name") or Path(r.get("cwd", "")).name,
                session_name=r.get("session_name", ""),
                model=r.get("model", ""),
                started_at=r.get("started_at", ""),
                git_branch=r.get("git_branch", ""),
                agent=r.get("agent") or "claude",
                ended=True,
            ))
        return out

    def forget(self, session_id: str) -> None:
        if self._data.pop(session_id, None) is not None:
            _save(self._data)
