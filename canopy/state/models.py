"""Data models for agent state."""

from __future__ import annotations

import json
import shlex
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from canopy.constants import (
    ACTIVITY_HISTORY_LEN,
    AGENT_ICONS,
    ATTENTION_STATUSES,
    AgentStatus,
    SubAgentStatus,
)

SUBAGENT_RETENTION_SECONDS = 300


@dataclass(frozen=True)
class SubAgentInfo:
    """Info about a single sub-agent spawned by a parent session."""

    agent_id: str
    agent_type: str = ""
    status: SubAgentStatus = SubAgentStatus.RUNNING
    started_at: str = ""
    completed_at: str = ""
    last_message: str = ""
    transcript_path: str = ""

    @property
    def duration(self) -> str:
        """Human-readable duration like '12s' or '2m 15s'."""
        try:
            start = self.started_at or ""
            if not start:
                return "0s"
            started = datetime.fromisoformat(start.replace("Z", "+00:00"))
            if self.status == SubAgentStatus.COMPLETED and self.completed_at:
                end = datetime.fromisoformat(self.completed_at.replace("Z", "+00:00"))
            else:
                end = datetime.now(timezone.utc)
            delta = int((end - started).total_seconds())
            if delta < 0:
                delta = 0
            if delta >= 60:
                return f"{delta // 60}m {delta % 60:02d}s"
            return f"{delta}s"
        except (ValueError, TypeError):
            return "?"


@dataclass
class AgentState:
    """State of a single Claude Code agent/session."""

    session_id: str
    status: AgentStatus = AgentStatus.IDLE
    cwd: str = ""
    project_name: str = ""
    session_name: str = ""
    model: str = ""
    last_event: str = ""
    last_event_time: str = ""
    last_tool: str = ""
    notification_message: str | None = None
    started_at: str = ""
    tool_count: int = 0
    error_count: int = 0
    subagents: list[SubAgentInfo] = field(default_factory=list)
    compact_count: int = 0
    last_compact_time: str = ""
    task_completed_count: int = 0
    activity_history: list[int] = field(default_factory=lambda: [0] * ACTIVITY_HISTORY_LEN)
    # Git context
    git_branch: str = ""
    git_dirty_count: int = 0
    # Process tracking — used to detect dead sessions
    pid: int | None = None
    # tmux mapping (filled by hook / navigator)
    tmux_window: str = ""
    tmux_pane: str = ""
    tmux_session: str = ""
    tmux_window_index: str = ""
    term_program: str = ""
    tool_request_summary: str | None = None
    question: dict | None = None  # {text, header, options[], more} while WAITING_ANSWER
    # Set by the dashboard (not persisted): stuck/loop flag and original project name
    flag: str = ""
    orig_name: str = ""
    # Which CLI produced this session: "claude" | "copilot" | "antigravity"
    agent: str = "claude"
    # Parent session_id when spawned by another agent via `canopy spawn`
    parent_id: str = ""
    # Not running: remembered from an earlier run (see canopy.registry); resume with →
    ended: bool = False

    @property
    def resume_command(self) -> str | None:
        """Shell command that resumes this session, or None if it can't be resumed by id."""
        if self.agent == "copilot":
            return f"copilot --resume={self.session_id}"
        if self.agent == "antigravity":
            # App/IDE conversations live in ~/.gemini/antigravity, not the CLI's default dir.
            agy = shutil.which("agy") or str(Path.home() / ".gemini" / "bin" / "agy")
            return f"{shlex.quote(agy)} --app_data_dir=antigravity --conversation {self.session_id}"
        return f"claude --resume {self.session_id}"

    @property
    def compact_command(self) -> str:
        """Slash command that compacts the context. Claude Code, Copilot CLI and agy all use /compact."""
        return "/compact"

    @property
    def agent_label(self) -> str:
        return {"copilot": "COPILOT", "antigravity": "AGY"}.get(self.agent, "")

    @property
    def agent_icon(self) -> tuple[str, str, str]:
        """Return (glyph, label, hex_color) for this agent kind."""
        return AGENT_ICONS.get(self.agent, AGENT_ICONS["claude"])

    @property
    def subagent_count(self) -> int:
        """Count of currently running sub-agents."""
        return len(self.running_subagents)

    @property
    def uptime(self) -> str:
        """Human-readable uptime string like '2h 15m'."""
        if not self.started_at:
            return "0m"
        try:
            started = datetime.fromisoformat(self.started_at.replace("Z", "+00:00"))
            delta = datetime.now(timezone.utc) - started
            hours, remainder = divmod(int(delta.total_seconds()), 3600)
            minutes = remainder // 60
            return f"{hours}h {minutes:02d}m"
        except (ValueError, TypeError):
            return "?"

    @property
    def needs_attention(self) -> bool:
        """True if agent is waiting for user input or has an error."""
        return self.status in ATTENTION_STATUSES

    @property
    def running_subagents(self) -> list[SubAgentInfo]:
        """Sub-agents currently running."""
        return [s for s in self.subagents if s.status == SubAgentStatus.RUNNING]

    @property
    def completed_subagents(self) -> list[SubAgentInfo]:
        """Sub-agents that have completed."""
        return [s for s in self.subagents if s.status == SubAgentStatus.COMPLETED]

    def visible_subagents(self, limit: int = 6) -> list[SubAgentInfo]:
        """Sub-agents to display: running first, then completed, capped at *limit*."""
        running = self.running_subagents[:limit]
        remaining = max(0, limit - len(running))
        completed = self.completed_subagents[:remaining]
        return running + completed

    @classmethod
    def from_json_file(cls, path: Path) -> AgentState:
        """Load state from a JSON file on disk."""
        data = json.loads(path.read_text())
        status_raw = data.get("status", "IDLE")
        try:
            status = AgentStatus(status_raw)
        except ValueError:
            status = AgentStatus.IDLE
        # Parse subagents dict → list, pruning completed entries older than retention
        subagents_raw = data.get("subagents", {})
        subagents: list[SubAgentInfo] = []
        now = datetime.now(timezone.utc)
        if isinstance(subagents_raw, dict):
            for aid, info in subagents_raw.items():
                if not isinstance(info, dict):
                    continue
                si = SubAgentInfo(
                    agent_id=info.get("agent_id", aid),
                    agent_type=info.get("agent_type", ""),
                    status=info.get("status", SubAgentStatus.RUNNING),
                    started_at=info.get("started_at", ""),
                    completed_at=info.get("completed_at", ""),
                    last_message=info.get("last_message", ""),
                    transcript_path=info.get("transcript_path", ""),
                )
                # Prune completed sub-agents older than retention period
                if si.status == SubAgentStatus.COMPLETED and si.completed_at:
                    try:
                        completed = datetime.fromisoformat(si.completed_at.replace("Z", "+00:00"))
                        if (now - completed).total_seconds() > SUBAGENT_RETENTION_SECONDS:
                            continue
                    except (ValueError, TypeError):
                        pass
                subagents.append(si)

        return cls(
            session_id=data.get("session_id", path.stem),
            status=status,
            cwd=data.get("cwd", ""),
            project_name=data.get("project_name", ""),
            session_name=data.get("session_name", ""),
            model=data.get("model", ""),
            last_event=data.get("last_event", ""),
            last_event_time=data.get("last_event_time", ""),
            last_tool=data.get("last_tool", ""),
            notification_message=data.get("notification_message"),
            started_at=data.get("started_at", ""),
            tool_count=data.get("tool_count", 0),
            error_count=data.get("error_count", 0),
            subagents=subagents,
            compact_count=data.get("compact_count", 0),
            last_compact_time=data.get("last_compact_time", ""),
            task_completed_count=data.get("task_completed_count", 0),
            git_branch=data.get("git_branch", ""),
            git_dirty_count=data.get("git_dirty_count", 0),
            activity_history=data.get("activity_history", [0] * ACTIVITY_HISTORY_LEN),
            pid=data.get("pid"),
            tmux_window=data.get("tmux_window", ""),
            tmux_pane=data.get("tmux_pane", ""),
            tmux_session=data.get("tmux_session", ""),
            tmux_window_index=data.get("tmux_window_index", ""),
            term_program=data.get("term_program", ""),
            tool_request_summary=data.get("tool_request_summary"),
            question=data.get("question") if isinstance(data.get("question"), dict) else None,
            agent=data.get("agent") or "claude",
            parent_id=data.get("parent_id", ""),
        )


@dataclass
class StatusSummary:
    """Aggregate counts across all agents."""

    working: int = 0
    idle: int = 0
    waiting_permission: int = 0
    waiting_answer: int = 0
    error: int = 0
    total_tools: int = 0

    @property
    def total(self) -> int:
        return self.working + self.idle + self.waiting_permission + self.waiting_answer + self.error

    @property
    def attention_count(self) -> int:
        return self.waiting_permission + self.waiting_answer + self.error

    def status_line(self) -> str:
        """Compact one-liner: W:3 [!]:2 I:1"""
        parts = []
        if self.working:
            parts.append(f"W:{self.working}")
        if self.waiting_permission:
            parts.append(f"[!]:{self.waiting_permission}")
        if self.waiting_answer:
            parts.append(f"[?]:{self.waiting_answer}")
        if self.error:
            parts.append(f"E:{self.error}")
        if self.idle:
            parts.append(f"I:{self.idle}")
        return "  ".join(parts) if parts else "no agents"

    @classmethod
    def from_agents(cls, agents: list[AgentState]) -> StatusSummary:
        s = cls()
        for a in agents:
            s.total_tools += a.tool_count
            match a.status:
                case AgentStatus.WORKING:
                    s.working += 1
                case AgentStatus.IDLE:
                    s.idle += 1
                case AgentStatus.WAITING_PERMISSION:
                    s.waiting_permission += 1
                case AgentStatus.WAITING_ANSWER:
                    s.waiting_answer += 1
                case AgentStatus.ERROR:
                    s.error += 1
        return s


@dataclass
class ActionItem:
    """A single item in the action queue."""

    letter: str
    agent: AgentState
    actionable: bool  # True for PERM (y/n), False for WAIT/ERR (jump only)
    summary: str


# Sort priority for attention agents: PERM first, then WAIT, then ERR.
_ACTION_PRIORITY: dict[AgentStatus, int] = {
    AgentStatus.WAITING_PERMISSION: 0,
    AgentStatus.WAITING_ANSWER: 1,
    AgentStatus.ERROR: 2,
}


def build_action_queue(agents: list[AgentState]) -> list[ActionItem]:
    """Build the action queue from agents needing attention.

    Filters to attention agents, sorts PERM > WAIT > ERR, assigns
    letters ``a``–``z`` (max 26 items).  Within the same status tier,
    tmux-reachable agents (``tmux_window`` set) are listed first so
    pressing ``y`` auto-focuses an agent that can be approved via
    send-keys.
    """
    attention = [a for a in agents if a.status in ATTENTION_STATUSES]
    attention.sort(
        key=lambda a: (
            _ACTION_PRIORITY.get(a.status, 99),
            0 if a.tmux_window else 1,
        )
    )

    items: list[ActionItem] = []
    for i, agent in enumerate(attention[:26]):
        letter = chr(ord("a") + i)
        actionable = agent.status == AgentStatus.WAITING_PERMISSION
        summary = agent.notification_message or agent.tool_request_summary or ""
        items.append(
            ActionItem(
                letter=letter,
                agent=agent,
                actionable=actionable,
                summary=summary,
            )
        )
    return items
