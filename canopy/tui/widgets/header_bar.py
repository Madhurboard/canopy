"""Styled header bar with usage and provider limits."""
from __future__ import annotations

import time

from textual.widgets import Static
from rich.text import Text

from canopy.constants import GREEN, RED, YELLOW, GREY, CYAN
from canopy.usage.models import UsageSummary


class HeaderBar(Static):
    """Usage overview and per-provider quota lines."""

    DEFAULT_CSS = """
    HeaderBar {
        height: 1;
        padding: 0 1;
        text-style: bold;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(Text(" \u25b2 CANOPY", style=f"bold {GREEN}"), **kwargs)
        self._usage: UsageSummary | None = None
        self._limits: dict | None = None  # plan rate limits (see canopy.limits)
        self._quotas: dict[str, dict | None] = {}  # extra agents, see canopy.quota

    def update_usage(self, usage: UsageSummary) -> None:
        """Update the daily usage summary."""
        self._usage = usage
        self._refresh_display()

    def update_limits(self, limits: dict | None) -> None:
        """Update plan rate-limit data (5h / weekly) shown on line 2."""
        self._limits = limits
        self._refresh_display()

    def update_quotas(self, quotas: dict[str, dict | None]) -> None:
        """Quota for Antigravity / Copilot (see canopy.quota), one header line each."""
        self._quotas = quotas
        self._refresh_display()

    @staticmethod
    def _fmt_reset(resets_at) -> str:
        try:
            secs = int(float(resets_at) - time.time())
        except (TypeError, ValueError):
            return ""
        if secs <= 0:
            return "now"
        d, rem = divmod(secs, 86400)
        h, rem = divmod(rem, 3600)
        m = rem // 60
        if d:
            return f"{d}d{h}h"
        return f"{h}h{m:02d}m" if h else f"{m}m"

    def _render_quota_line(
        self, text: Text, tag: str, data: dict | None,
        windows: tuple[tuple[str, str], ...],
    ) -> None:
        text.append("\n")
        text.append(f" {tag:<6} ", style=f"bold {CYAN}")
        shown = False
        for key, label in windows:
            w = (data or {}).get(key)
            if not isinstance(w, dict) or w.get("used_percentage") is None:
                continue
            pct = float(w["used_percentage"])
            color = GREEN if pct < 60 else YELLOW if pct < 85 else RED
            filled = max(0, min(10, round(pct / 10)))
            if shown:
                text.append(" \u2502 ", style=f"dim {GREY}")
            text.append(f"{label} ", style="dim")
            text.append("\u2588" * filled, style=color)
            text.append("\u2591" * (10 - filled), style=f"dim {GREY}")
            text.append(f" {pct:.0f}%", style=f"bold {color}")
            if w.get("detail") and key == "month":
                text.append(f" ({w['detail']})", style="dim")
            reset = self._fmt_reset(w.get("resets_at"))
            if reset:
                text.append(f" resets {reset}", style="dim")
            shown = True
        if not shown:
            hint = (data or {}).get("hint")
            text.append(hint if hint else "\u2014", style=f"dim {GREY}")

    def _render_quota_lines(self, text: Text) -> None:
        windows = (("five_hour", "5h"), ("seven_day", "Week"))
        self._render_quota_line(text, "CLAUDE", self._limits, windows)
        self._render_quota_line(text, "AGY", self._quotas.get("antigravity"), windows)
        self._render_quota_line(text, "CP", self._quotas.get("copilot"), (("month", "Month"),))

    def _refresh_display(self) -> None:
        text = Text()

        # Branding
        text.append(" \u25b2", style=f"bold {GREEN}")
        text.append(" CANOPY", style="bold #D9A04E")
        if self._usage is not None:
            self._render_usage_inline(text, self._usage)

        self._render_quota_lines(text)
        self.update(text)

    @staticmethod
    def _fmt_tokens(n: int) -> str:
        """Format token count: 1234567 -> '1.2M', 12345 -> '12K', 999 -> '999'."""
        if n >= 1_000_000:
            return f"{n / 1_000_000:.1f}M"
        if n >= 1_000:
            return f"{n / 1_000:.0f}K"
        return str(n)

    def _render_usage_inline(self, text: Text, usage: UsageSummary) -> None:
        """Append a compact summary of today's Claude Code usage."""
        text.append(" \u2500\u2500\u2500 ", style=f"dim {GREY}")
        text.append("Today (Claude only) ", style="dim")
        cost = usage.total_cost
        if cost >= 100:
            cost_color = RED
        elif cost >= 50:
            cost_color = YELLOW
        else:
            cost_color = GREEN
        text.append("~$", style="dim")
        text.append(f"{cost:.2f}", style=f"bold {cost_color}")
        text.append(" \u00b7 ", style=f"dim {GREY}")
        text.append(f"In {self._fmt_tokens(usage.total_input)}", style="bold white")
        text.append(" \u00b7 ", style=f"dim {GREY}")
        text.append(f"Out {self._fmt_tokens(usage.total_output)}", style="bold white")
        text.append(" \u00b7 ", style=f"dim {GREY}")
        text.append(f"Total {self._fmt_tokens(usage.total_tokens)}", style="bold white")
