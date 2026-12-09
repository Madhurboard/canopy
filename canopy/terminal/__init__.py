"""Multi-terminal backend support (iTerm2, Terminal.app, Ghostty)."""
from canopy.terminal.backend import TerminalBackend
from canopy.terminal.detect import get_backend

__all__ = ["TerminalBackend", "get_backend"]
