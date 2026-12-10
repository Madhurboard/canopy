"""The coding agents Canopy can start and track."""

from __future__ import annotations

import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AgentKind:
    key: str        # value stored in state files ("claude" | "copilot" | "antigravity")
    label: str
    hotkey: str
    install_hint: str


KINDS: tuple[AgentKind, ...] = (
    AgentKind("claude", "Claude Code", "c", "https://docs.claude.com/en/docs/claude-code"),
    AgentKind("copilot", "GitHub Copilot CLI", "p", "npm install -g @github/copilot"),
    AgentKind("antigravity", "Antigravity (agy)", "a", "https://antigravity.google"),
)


def agy_path() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    p = Path.home() / ".gemini" / "bin" / "agy"
    return str(p) if p.is_file() else None


def launch_command(key: str) -> str | None:
    """Shell command that starts a fresh interactive session, or None if not installed."""
    if key == "claude":
        return "claude" if shutil.which("claude") else None
    if key == "copilot":
        if shutil.which("copilot"):
            return "copilot"
        if shutil.which("gh"):
            try:  # `gh copilot` downloads/launches the Copilot CLI
                r = subprocess.run(["gh", "copilot", "--help"], capture_output=True, timeout=10)
                if r.returncode == 0:
                    return "gh copilot"
            except (OSError, subprocess.SubprocessError):
                pass
        return None
    if key == "antigravity":
        agy = agy_path()
        # Same data dir as the app/IDE, so the new conversation shows up there too.
        return f"{shlex.quote(agy)} --app_data_dir=antigravity" if agy else None
    return None


def append_launch_flags(
    cmd: str,
    key: str,
    model: str | None = None,
    effort: str | None = None,
) -> str:
    """Append --model and --effort/--reasoning-effort flags to a base launch command."""
    parts = [cmd]
    if model:
        parts.append(f"--model {shlex.quote(model)}")
    if effort:
        effort_flag = "--reasoning-effort" if key == "copilot" else "--effort"
        parts.append(f"{effort_flag} {shlex.quote(effort)}")
    return " ".join(parts)


def kind(key: str) -> AgentKind:
    return next((k for k in KINDS if k.key == key), KINDS[0])
