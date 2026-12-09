"""Canopy — mission-control TUI for Claude Code, Copilot CLI, and Antigravity sessions."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("canopy-tui")
except PackageNotFoundError:
    __version__ = "0.5.0"
