"""Canopy — mission-control TUI for Claude Code, Copilot CLI, and Antigravity sessions."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("canopy-tui")
except PackageNotFoundError:
    __version__ = "0.5.0"


def _migrate_legacy_config() -> None:
    """One-time move of settings kept under the pre-rename directory name."""
    from pathlib import Path

    old = Path.home() / ".config" / ("clor" + "ch")
    new = Path.home() / ".config" / "canopy"
    try:
        if old.is_dir() and not new.exists():
            old.rename(new)
    except OSError:
        pass


_migrate_legacy_config()
