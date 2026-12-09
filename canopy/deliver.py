"""Type text into an agent's tmux pane."""
from __future__ import annotations

import subprocess


def type_into_tmux(agent, text: str, enter: bool = True) -> str | None:
    """Send *text* (and Enter) to the pane running *agent*. Returns "tmux" or None."""
    from canopy.features import find_pane_id
    from canopy.tmux.session import TmuxSession

    if getattr(agent, "ended", False):
        return None
    pane = find_pane_id(agent)
    if pane:
        if subprocess.run(["tmux", "send-keys", "-t", pane, "-l", text], capture_output=True).returncode == 0:
            if enter:
                subprocess.run(["tmux", "send-keys", "-t", pane, "Enter"], capture_output=True)
            return "tmux"
    if agent.tmux_window:
        tmux = TmuxSession(session_name=agent.tmux_session or None)
        if tmux.is_available() and tmux.exists():
            wt = agent.tmux_window_index or agent.tmux_window
            target = tmux.get_pane_target(wt, agent.tmux_pane or "0")
            if tmux.send_keys(target, text, literal=True):
                if enter:
                    tmux.send_keys(target, "Enter")
                return "tmux"
    return None
