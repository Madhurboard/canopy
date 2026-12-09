"""Colors, status definitions, and UI constants."""

from __future__ import annotations

from enum import Enum


class AgentStatus(str, Enum):
    """Possible states of a Claude Code agent."""

    WORKING = "WORKING"
    IDLE = "IDLE"
    WAITING_PERMISSION = "WAITING_PERMISSION"
    WAITING_ANSWER = "WAITING_ANSWER"
    ERROR = "ERROR"


class SubAgentStatus(str, Enum):
    """Possible states of a sub-agent."""

    RUNNING = "running"
    COMPLETED = "completed"


import os as _os

# Palettes. Default "forest" is matched to a dark misty-forest wallpaper
# (moss, teal mist, amber leaves, rust).  Set CANOPY_THEME=nord for the original.
THEMES = {
    "forest": {
        "bg": "#1B2A24", "green": "#A8C686", "cyan": "#7FBFB0", "pink": "#C79AB0",
        "red": "#E0735C", "yellow": "#E8B25F", "grey": "#8A9A86", "fg": "#E6E2D3",
        "dim": "#56685A", "border": "#4E6B57", "accent": "#D9A04E", "bright": "#F5F0E1",
    },
    "nord": {
        "bg": "#2E3440", "green": "#A3BE8C", "cyan": "#88C0D0", "pink": "#B48EAD",
        "red": "#BF616A", "yellow": "#EBCB8B", "grey": "#616E88", "fg": "#D8DEE9",
        "dim": "#4C566A", "border": "#4C566A", "accent": "#88C0D0", "bright": "#ECEFF4",
    },
}
THEME = THEMES.get(_os.environ.get("CANOPY_THEME", "forest"), THEMES["forest"])

# Display mapping: symbol, label, hex color
STATUS_DISPLAY: dict[AgentStatus, tuple[str, str, str]] = {
    AgentStatus.WORKING:            (">>>", "WORK", THEME["green"]),
    AgentStatus.IDLE:               ("---", "IDLE", THEME["grey"]),
    AgentStatus.WAITING_PERMISSION: ("[!]", "PERM", THEME["red"]),
    AgentStatus.WAITING_ANSWER:     ("[?]", "WAIT", THEME["yellow"]),
    AgentStatus.ERROR:              ("[X]", "ERR",  THEME["pink"]),
}

# Per-agent ASCII badge, display name, hex color (exact 2-cell width)
AGENT_ICONS: dict[str, tuple[str, str, str]] = {
    "claude":      ("CC", "Claude",      THEME["accent"]),
    "copilot":     ("CP", "Copilot",     THEME["cyan"]),
    "antigravity": ("AG", "Antigravity", THEME["pink"]),
}

# Statuses that need user attention (used by "jump to next red")
ATTENTION_STATUSES = frozenset({
    AgentStatus.WAITING_PERMISSION,
    AgentStatus.WAITING_ANSWER,
    AgentStatus.ERROR,
})

# Convenience aliases — single source of truth for TUI and tmux colours.
GREEN  = THEME["green"]
CYAN   = THEME["cyan"]
PINK   = THEME["pink"]
RED    = THEME["red"]
YELLOW = THEME["yellow"]
GREY   = THEME["grey"]
DIM    = THEME["dim"]
BORDER = THEME["border"]
ACCENT = THEME["accent"]

# Activity history length (sparkline points)
ACTIVITY_HISTORY_LEN = 10

# Extended sparkline width for telemetry panel
TELEMETRY_HISTORY_LEN = 30

# How many poll ticks (0.5s each) to accumulate before pushing a sparkline point
# 10 ticks × 0.5s = 5s per bucket → 30 slots × 5s = 2.5 min visible history
TELEMETRY_BUCKET_TICKS = 10

# Sparkline characters (8 levels)
SPARKLINE_CHARS = "▁▂▃▄▅▆▇█"

# Braille spinner frames for WORKING status animation
BRAILLE_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

# Global animation tick interval (seconds)
ANIM_INTERVAL = 0.25

# Context window capacity (tokens) for Claude models.
# Default for unknown models; use model_context_capacity() for model-aware lookup.
CONTEXT_WINDOW_CAPACITY = 200_000

# Known model prefix → context window size (tokens).
_MODEL_CAPACITY: dict[str, int] = {
    "claude-opus-4": 1_000_000,
    "claude-sonnet-4": 200_000,
    "claude-haiku-4": 200_000,
    "claude-3-5-sonnet": 200_000,
    "claude-3-5-haiku": 200_000,
    "claude-3-opus": 200_000,
    "gpt-4o": 128_000,
    "gpt-4.1": 1_000_000,
    "gpt-5": 400_000,
    "gpt-6": 400_000,
    "o3": 200_000,
    "o4": 200_000,
    "gemini-2": 1_000_000,
    "gemini-3": 1_000_000,
    "gemini-4": 1_000_000,
}


def model_context_capacity(model: str) -> int:
    """Return context window capacity for a model string.

    Matches against known prefixes, falling back to CONTEXT_WINDOW_CAPACITY.
    """
    if model:
        low = model.lower()
        for prefix, capacity in _MODEL_CAPACITY.items():
            if low.startswith(prefix):
                return capacity
    return CONTEXT_WINDOW_CAPACITY


def context_pct_color(pct: float) -> str:
    """Return color hex for a context window percentage."""
    if pct >= 80:
        return RED
    if pct >= 60:
        return YELLOW
    return GREEN
