"""Paths and default configuration."""

from __future__ import annotations

import os
from pathlib import Path

# State directory — ephemeral, lives in /tmp
STATE_DIR = Path(os.environ.get("CANOPY_STATE_DIR", "/tmp/canopy/state"))

# Hook installation target
HOOKS_DATA_DIR = Path.home() / ".local" / "share" / "canopy" / "hooks"

# Claude Code settings
CLAUDE_SETTINGS_PATH = Path.home() / ".claude" / "settings.json"
CLAUDE_HISTORY_PATH = Path.home() / ".claude" / "history.jsonl"

# tmux
TMUX_SESSION_NAME = os.environ.get("CANOPY_SESSION", "claude")
TMUX_ORCH_WINDOW = "orch"

# Auto-approve rules
RULES_PATH = Path.home() / ".config" / "canopy" / "rules.yaml"

# Polling
STATE_POLL_INTERVAL_MS = 500
USAGE_POLL_INTERVAL = 10.0
