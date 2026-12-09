"""Styled header bar with Unicode separators, tmux session name, and counts."""
from __future__ import annotations

import time

from textual.widgets import Static
from rich.text import Text

from canopy.state.models import StatusSummary
from canopy.constants import GREEN, RED, YELLOW, PINK, GREY, CYAN, BRAILLE_SPINNER


class HeaderBar(Static):
    """1-line header: status counts + usage overview inline."""

    DEFAULT_CSS = """
    HeaderBar {
        height: 1;
        padding: 0 1;
        text-style: bold;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(Text(" \u25b2 CANOPY", style=f"bold {GREEN}"), **kwargs)
        self._tmux_session: str = ""
        self._anim_frame: int = 0
        self._summary: StatusSummary | None = None
        self._yolo: bool = False
        self._usage: object | None = None  # UsageSummary, lazy import
        self._limits: dict | None = None  # plan rate limits (see canopy.limits)
        self._forecast = None  # canopy.extras.LimitsForecast
        self._quotas: dict[str, dict | None] = {}  # extra agents, see canopy.quota
        # tools/min tracking
        self._prev_total_tools: int = 0
        self._prev_time: float = time.monotonic()
        self._tools_per_min: float = 0.0

    def set_tmux_session(self, name: str) -> None:
        """Set the tmux session name for display."""
        self._tmux_session = name

    def set_yolo(self, enabled: bool) -> None:
        """Toggle the YOLO badge display."""
        self._yolo = enabled
        self._refresh_display()

    def tick_animation(self, frame: int) -> None:
        """Advance animation frame and re-render if there are working agents."""
        self._anim_frame = frame
        if self._summary and (self._summary.working > 0 or self._yolo):
            self._refresh_display()

    def update_usage(self, usage) -> None:
        """Update the usage summary for the second header line."""
        self._usage = usage
        self._refresh_display()

    def set_forecast(self, forecast) -> None:
        self._forecast = forecast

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

    def _append_forecast(self, text: Text, key: str, w: dict) -> None:
        """Append '→ full in 2h10m' when the current burn would hit 100% before reset."""
        if self._forecast is None:
            return
        from canopy.extras import fmt_hours

        h = self._forecast.hours_to_full(key)
        if h is None:
            return
        try:
            to_reset = (float(w.get("resets_at")) - time.time()) / 3600
        except (TypeError, ValueError):
            to_reset = None
        if to_reset is not None and h > to_reset:
            text.append(" \u2713 ok", style=f"dim {GREEN}")
        else:
            col = RED if h < 1 else YELLOW
            text.append(f" \u26a0 full in {fmt_hours(h)}", style=f"bold {col}")

    def _render_limits_line(self, text: Text) -> None:
        text.append("\n")
        text.append(" LIMITS ", style=f"bold {CYAN}")
        limits = self._limits or {}
        shown = False
        for key, label in (("five_hour", "5h"), ("seven_day", "Week")):
            w = limits.get(key)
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
            reset = self._fmt_reset(w.get("resets_at"))
            if reset:
                text.append(f" resets {reset}", style="dim")
            self._append_forecast(text, key, w)
            shown = True
        if not shown:
            text.append("no data yet \u2014 run `canopy limits-setup`, then send a message in Claude Code",
                        style="dim")

    _QUOTA_LINES = (
        ("antigravity", "AGY", (("five_hour", "5h"), ("seven_day", "Week")),
         "no data \u2014 is `agy` signed in?"),
        ("copilot", "COPILOT", (("month", "Month"),),
         "no data \u2014 set CANOPY_COPILOT_TOKEN to show premium requests"),
    )

    def _render_quota_lines(self, text: Text) -> None:
        for agent, tag, windows, empty_hint in self._QUOTA_LINES:
            if agent not in self._quotas:
                continue
            data = self._quotas.get(agent)
            text.append("\n")
            text.append(f" {tag:<7} ", style=f"bold {CYAN}")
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
                text.append(empty_hint, style="dim")

    def update_summary(self, summary: StatusSummary) -> None:
        self._summary = summary
        # Compute tools/min delta rate
        now = time.monotonic()
        elapsed = now - self._prev_time
        if elapsed >= 3.0:  # Update rate every 3+ seconds to avoid jitter
            delta_tools = summary.total_tools - self._prev_total_tools
            if delta_tools >= 0:
                self._tools_per_min = delta_tools / elapsed * 60.0
            self._prev_total_tools = summary.total_tools
            self._prev_time = now
        self._refresh_display()

    def _refresh_display(self) -> None:
        summary = self._summary
        if summary is None:
            return
        text = Text()

        # Branding
        text.append(" \u25b2", style=f"bold {GREEN}")
        text.append(" CANOPY", style="bold #D9A04E")
        if self._yolo:
            # Blinking warning badge — alternates every 2 frames
            if self._anim_frame % 4 < 2:
                text.append(" \u26a0 YOLO ", style=f"bold white on {RED}")
            else:
                text.append(" \u26a0 YOLO ", style=f"bold {RED}")
        text.append(" \u2500\u2500\u2500 ", style=f"dim {GREY}")

        # tmux session name (if available)
        if self._tmux_session:
            text.append(self._tmux_session, style=f"{CYAN}")
            text.append(" \u2500\u2500\u2500 ", style=f"dim {GREY}")

        # Status counts — full words
        if summary.working > 0:
            spinner = BRAILLE_SPINNER[self._anim_frame % len(BRAILLE_SPINNER)]
            text.append(f"{spinner} ", style=f"bold {GREEN}")
        text.append("Working: ", style="dim")
        text.append(str(summary.working), style=f"bold {GREEN}")
        text.append(" \u2502 ", style=f"dim {GREY}")

        text.append("Idle: ", style="dim")
        text.append(str(summary.idle), style=f"{GREY}")
        text.append(" \u2502 ", style=f"dim {GREY}")

        text.append("Perm: ", style="dim")
        text.append(str(summary.waiting_permission), style=f"bold {RED}")
        text.append(" \u2502 ", style=f"dim {GREY}")

        text.append("Ask: ", style="dim")
        text.append(str(summary.waiting_answer), style=f"bold {YELLOW}")
        text.append(" \u2502 ", style=f"dim {GREY}")

        text.append("Errors: ", style="dim")
        text.append(str(summary.error), style=f"bold {PINK}")

        # tools/min rate
        if self._tools_per_min >= 1.0:
            text.append(" \u2502 ", style=f"dim {GREY}")
            text.append(f"{int(self._tools_per_min)} t/m", style="dim")

        # Agent total
        text.append(" \u2500\u2500\u2500 ", style=f"dim {GREY}")
        text.append(f"{summary.total} agents", style=f"bold {CYAN}")

        # Inline usage stats (today)
        if self._usage is not None:
            self._render_usage_inline(text, self._usage)

        self._render_limits_line(text)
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

    def _render_usage_inline(self, text: Text, usage) -> None:
        """Append today's usage stats inline after agent count."""
        text.append(" \u2500\u2500\u2500 ", style=f"dim {GREY}")
        text.append("Today: ", style="dim")

        # Cost (API equivalent)
        cost = usage.total_cost
        if cost >= 100:
            cost_color = RED
        elif cost >= 50:
            cost_color = YELLOW
        else:
            cost_color = GREEN
        text.append("~$", style="dim")
        text.append(f"{cost:.2f}", style=f"bold {cost_color}")

        text.append(" \u2502 ", style=f"dim {GREY}")

        # In/Out tokens (input excludes cache_read — only new tokens)
        text.append("In: ", style="dim")
        text.append(self._fmt_tokens(usage.total_input), style="bold white")
        text.append(" Out: ", style="dim")
        text.append(self._fmt_tokens(usage.total_output), style="bold white")

        text.append(" \u2502 ", style=f"dim {GREY}")

        # Cache hit rate
        cache = usage.cache_hit_rate
        if cache >= 80:
            cache_color = GREEN
        elif cache >= 50:
            cache_color = YELLOW
        else:
            cache_color = RED
        text.append("Cache: ", style="dim")
        text.append(f"{cache:.0f}%", style=f"bold {cache_color}")

        text.append(" \u2502 ", style=f"dim {GREY}")

        # Messages
        text.append("Msgs: ", style="dim")
        text.append(f"{usage.message_count}", style=f"bold {CYAN}")

        # Burn rate (only if meaningful)
        if usage.burn_rate >= 0.01:
            text.append(" \u2502 ", style=f"dim {GREY}")
            text.append("Burn: ", style="dim")
            text.append(f"${usage.burn_rate:.2f}/hr", style=f"bold {YELLOW}")
