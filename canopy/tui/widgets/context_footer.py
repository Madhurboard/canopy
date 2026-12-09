"""Context-sensitive footer showing relevant keybindings."""
from __future__ import annotations

from textual.widgets import Static
from rich.text import Text

from canopy.constants import CYAN, GREEN, GREY, PINK, RED


class ContextFooter(Static):
    """Shows different keybindings depending on current state.

    Three tiers:
    - "default"  — no actions pending
    - "actions"  — actions pending, select with letter keys
    - "approval" — action selected, y/n/Esc prompt
    """

    DEFAULT_CSS = """
    ContextFooter {
        height: 4;
        padding: 0 1;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__("", **kwargs)
        self._mode = "default"

    def set_mode(self, mode: str) -> None:
        """Switch footer mode: 'default', 'actions', or 'approval'."""
        if mode == self._mode:
            return
        self._mode = mode
        self._render_footer()

    @property
    def mode(self) -> str:
        return self._mode

    def _render_footer(self) -> None:
        text = Text()

        if self._mode == "approval":
            # Tier 3: action selected — only approval keys
            text.append(" >>> ", style=f"bold {GREEN}")
            text.append("[y]", style=f"bold {GREEN}")
            text.append(" APPROVE  ", style=f"{GREY}")
            text.append("[n]", style=f"bold {RED}")
            text.append(" DENY  ", style=f"{GREY}")
            text.append("[Esc]", style=f"bold {CYAN}")
            text.append(" cancel", style=f"{GREY}")

        elif self._mode == "actions":
            # Tier 2: actions pending — action keys prominent
            text.append(" [a-z]", style=f"bold {CYAN}")
            text.append("select action ", style=f"{GREY}")
            text.append("[Y]", style=f"bold {GREEN}")
            text.append("approve all ", style=f"{GREY}")
            text.append("│ ", style=f"dim {GREY}")
            text.append("[j/k]", style=f"bold {CYAN}")
            text.append("nav ", style=f"{GREY}")
            text.append("[->]", style=f"bold {CYAN}")
            text.append("jump ", style=f"{GREY}")
            text.append("[?]", style=f"bold {CYAN}")
            text.append("help ", style=f"{GREY}")
            text.append("[q]", style=f"bold {CYAN}")
            text.append("uit", style=f"{GREY}")

        else:
            # Tier 1: default — two lines of labelled keys
            def k(key, label, last=False):
                text.append(f" [{key}]", style=f"bold {CYAN}")
                text.append(f" {label}", style=f"{GREY}")
            k("j/k", "move"); k("1-0", "select"); k("/", "filter"); k("\u2192", "jump to agent"); k("d", "details")
            k("?", "all keys"); k("q", "quit")
            text.append("\n")
            k("T", "new session"); k("B", "git worktree"); k("P", "preset"); k("C", "compact"); k("E", "nickname")
            k("G", "group by"); k("!", "yolo")
            text.append("\n")
            k("M", "message"); k("L", "collab"); k("H", "history"); k("U", "budget"); k("K", "kill"); k("Z", "restart"); k("O", "open VS Code"); k("A", "adopt all")
            text.append("\n")
            k("Tab", "focus stage"); k("F2", "back to dashboard"); k("F3/F4", "prev/next agent")

        self.update(text)
