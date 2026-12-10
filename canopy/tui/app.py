"""Main Textual TUI dashboard application — action-first control plane."""

from __future__ import annotations

import json
import shutil

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Input, Label, Static

from canopy.config import RULES_PATH
from canopy.extras import (
    CTX_ALERT_PCT,
    StuckDetector,
    load_names,
    make_worktree,
    save_name,
    warp_run,
)
from canopy.constants import (
    ANIM_INTERVAL,
    TELEMETRY_BUCKET_TICKS,
    TELEMETRY_HISTORY_LEN,
    AgentStatus,
)
from canopy.rules import RulesConfig, evaluate, load_rules, save_rules
from canopy.state.manager import StateManager
from canopy.state.models import ActionItem, AgentState, build_action_queue
from canopy.tui.widgets.agent_detail import AgentDetail
from canopy.tui.widgets.context_footer import ContextFooter
from canopy.tui.widgets.event_log import EventLog
from canopy.tui.widgets.header_bar import HeaderBar
from canopy.tui.widgets.session_list import ListHeader, SessionList
from canopy.tui.widgets.settings_panel import SettingsPanel
from canopy.tui.widgets.telemetry_panel import TelemetryPanel


def workspace_exists_now() -> bool:
    from canopy.features import workspace_exists
    return workspace_exists()


class PromptScreen(ModalScreen[str | None]):
    """Modal prompt that returns user input or None on escape."""

    DEFAULT_CSS = """
    PromptScreen {
        align: center middle;
    }
    PromptScreen > Vertical {
        width: 50;
        height: auto;
        border: solid;
        padding: 1 2;
    }
    PromptScreen Label {
        margin-bottom: 1;
        text-style: bold;
    }
    PromptScreen Input {
        width: 100%;
    }
    """

    def __init__(self, prompt: str, placeholder: str = "", value: str = "") -> None:
        super().__init__()
        self._value = value
        self._prompt = prompt
        self._placeholder = placeholder

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self._prompt)
            yield Input(value=self._value, placeholder=self._placeholder)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        self.dismiss(value if value else None)

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            self.dismiss(None)
            event.prevent_default()


class AgentPickerScreen(ModalScreen[str | None]):
    """Choose which agent to start: Claude, Copilot or Antigravity."""

    DEFAULT_CSS = """
    AgentPickerScreen { align: center middle; }
    AgentPickerScreen > Vertical { width: 50; height: auto; border: solid; padding: 1 2; }
    AgentPickerScreen Label { margin-bottom: 1; text-style: bold; }
    AgentPickerScreen OptionList { height: auto; border: none; }
    """

    def __init__(self, title: str, default: str = "claude") -> None:
        super().__init__()
        self._title = title
        self._default = default

    def compose(self) -> ComposeResult:
        from textual.widgets import OptionList
        from textual.widgets.option_list import Option
        from canopy.agents import KINDS, launch_command

        with Vertical():
            yield Label(self._title)
            yield OptionList(*[
                Option(
                    f"[{k.hotkey}] {k.label}"
                    + ("" if launch_command(k.key) else "  (not installed)"),
                    id=k.key,
                )
                for k in KINDS
            ])
            yield Label("enter select \u00b7 esc cancel")

    def on_mount(self) -> None:
        from textual.widgets import OptionList
        from canopy.agents import KINDS

        ol = self.query_one(OptionList)
        ol.highlighted = next((i for i, k in enumerate(KINDS) if k.key == self._default), 0)
        ol.focus()

    def on_option_list_option_selected(self, event) -> None:
        self.dismiss(event.option.id)

    def on_key(self, event: Key) -> None:
        from canopy.agents import KINDS

        if event.key == "escape":
            self.dismiss(None)
            event.prevent_default()
            return
        k = next((k for k in KINDS if k.hotkey == event.key), None)
        if k:
            self.dismiss(k.key)
            event.prevent_default()


class PresetPickerScreen(ModalScreen[str | None]):
    """Choose a team preset from ~/.config/canopy/presets.yaml."""

    DEFAULT_CSS = """
    PresetPickerScreen { align: center middle; }
    PresetPickerScreen > Vertical { width: 58; height: auto; border: solid; padding: 1 2; }
    PresetPickerScreen Label { margin-bottom: 1; text-style: bold; }
    PresetPickerScreen OptionList { height: auto; max-height: 14; border: none; }
    """

    def compose(self) -> ComposeResult:
        from textual.widgets import OptionList
        from textual.widgets.option_list import Option
        from canopy.features import load_presets

        presets = load_presets()
        with Vertical():
            yield Label("Spawn team preset")
            yield OptionList(*[
                Option(
                    f"{name}  ({', '.join(m.get('agent', 'claude') + (' [wt]' if m.get('worktree') else '') for m in members)})",
                    id=name,
                )
                for name, members in presets.items()
            ])
            yield Label("enter select \u00b7 esc cancel")

    def on_mount(self) -> None:
        from textual.widgets import OptionList
        ol = self.query_one(OptionList)
        ol.highlighted = 0
        ol.focus()

    def on_option_list_option_selected(self, event) -> None:
        self.dismiss(event.option.id)

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            self.dismiss(None)
            event.prevent_default()


class CollabThreadScreen(ModalScreen[None]):
    """Dedicated conversation view for inter-agent messages (canopy send) and file claims."""

    DEFAULT_CSS = """
    CollabThreadScreen { align: center middle; }
    CollabThreadScreen > Vertical {
        width: 84;
        height: 32;
        border: solid;
        padding: 1 2;
    }
    CollabThreadScreen VerticalScroll {
        height: 1fr;
    }
    """

    def compose(self) -> ComposeResult:
        from textual.containers import VerticalScroll

        with Vertical():
            yield Static(self._render_header(), id="collab-header")
            with VerticalScroll():
                yield Static(self._render_messages(), id="collab-body")
            yield Static("[r] refresh   [Esc/L] close", classes="dim")

    def _render_header(self) -> Text:
        from rich.text import Text
        from canopy.constants import CYAN, YELLOW

        t = Text()
        t.append("COLLAB THREADS", style=f"bold {YELLOW}")
        t.append("  (inter-agent messages)", style="dim")
        try:
            from canopy.collab import load_claims
            claims = load_claims()
            if claims:
                t.append("\nActive claims: ", style="dim")
                parts = [f"{p} ({c.get('agent', '?')}:{str(c.get('session_id', ''))[:6]})" for p, c in list(claims.items())[:5]]
                t.append(", ".join(parts), style=CYAN)
        except Exception:
            pass
        t.append("\n")
        return t

    def _render_messages(self) -> Text:
        import json as _json
        from datetime import datetime
        from rich.text import Text
        from canopy.collab import MESSAGES_PATH
        from canopy.constants import AGENT_ICONS, CYAN, GREY

        t = Text()
        if not MESSAGES_PATH.is_file():
            t.append("No inter-agent messages yet. Use `canopy send` or press [M].", style="dim")
            return t
        try:
            lines = MESSAGES_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]
        except OSError:
            t.append("Could not read messages.jsonl", style="dim")
            return t

        if not lines:
            t.append("No inter-agent messages yet.", style="dim")
            return t

        for ln in lines:
            try:
                rec = _json.loads(ln)
            except ValueError:
                continue
            ts = rec.get("ts")
            when = datetime.fromtimestamp(ts).strftime("%H:%M:%S") if isinstance(ts, (int, float)) else "--:--:--"
            fk = rec.get("from", "?")
            fid = str(rec.get("from_id", ""))[:8]
            fn = rec.get("from_name", "")
            tk = rec.get("to", "?")
            tid = str(rec.get("to_id", ""))[:8]
            tn = rec.get("to_name", "")
            msg = rec.get("text", "")

            t.append(f"{when} ", style=f"dim {GREY}")
            if fk in AGENT_ICONS:
                g, _, c = AGENT_ICONS[fk]
                t.append(f"{g}", style=f"bold {c}")
            t.append(f"{fk}:{fid or '?'}", style="bold white")
            if fn:
                t.append(f"@{fn}", style="dim")
            t.append(" -> ", style=f"bold {CYAN}")
            if tk in AGENT_ICONS:
                g, _, c = AGENT_ICONS[tk]
                t.append(f"{g}", style=f"bold {c}")
            t.append(f"{tk}:{tid or '?'}", style="bold white")
            if tn:
                t.append(f"@{tn}", style="dim")
            t.append("\n  ")
            t.append(msg, style="white")
            t.append("\n")
        return t

    def on_key(self, event: Key) -> None:
        if event.key in ("escape", "L", "q"):
            self.dismiss(None)
            event.prevent_default()
        elif event.key == "r":
            self.query_one("#collab-header", Static).update(self._render_header())
            self.query_one("#collab-body", Static).update(self._render_messages())
            event.prevent_default()


class HistoryScreen(ModalScreen[None]):
    """Cost per day / project for the last week."""

    DEFAULT_CSS = """
    HistoryScreen { align: center middle; }
    HistoryScreen > Vertical { width: 64; height: auto; max-height: 40; border: solid; padding: 1 2; }
    """

    def __init__(self, rows) -> None:
        super().__init__()
        self._rows = rows

    def compose(self) -> ComposeResult:
        from rich.text import Text as _T
        from canopy.constants import CYAN, GREEN, YELLOW
        t = _T()
        t.append("COST HISTORY (last 7 days)\n\n", style=f"bold {YELLOW}")
        total = sum(r[1] for r in self._rows)
        for day, tot, projs in self._rows:
            t.append(f"{day}  ", style="dim")
            t.append(f"${tot:>8.2f}\n", style=f"bold {GREEN}" if tot else "dim")
            for p, c in projs[:4]:
                t.append(f"    {p[:30]:<30s} ${c:>7.2f}\n", style="dim")
        t.append(f"\nWeek total ${total:.2f}  (tracked since first run; Esc to close)", style=f"bold {CYAN}")
        with Vertical():
            yield Static(t)

    def on_key(self, event: Key) -> None:
        self.dismiss(None)
        event.stop()


class HelpScreen(ModalScreen[None]):
    """Modal overlay showing grouped keybinding help."""

    DEFAULT_CSS = """
    HelpScreen {
        align: center middle;
    }
    HelpScreen > Vertical {
        width: 60;
        height: auto;
        max-height: 50;
        border: solid;
        padding: 1 2;
    }
    HelpScreen Static {
        width: 100%;
    }
    """

    def compose(self) -> ComposeResult:
        from rich.text import Text

        from canopy.constants import CYAN, GREEN, GREY, RED, YELLOW

        text = Text()
        text.append("CANOPY HELP\n\n", style=f"bold {CYAN}")

        text.append("QUESTIONS\n", style=f"bold {YELLOW}")
        text.append("  Pops up by itself when any agent asks you something;\n")
        text.append("  ", style="")
        text.append("[Q]", style=f"bold {CYAN}")
        text.append(" reopens it. Enter sends your answer.\n\n")

        text.append("PERMISSION APPROVAL\n", style=f"bold {YELLOW}")
        text.append("  1. Press ", style="")
        text.append("[a-z]", style=f"bold {CYAN}")
        text.append(" to select a pending action\n")
        text.append("  2. Read the full request message\n")
        text.append("  3. Press ", style="")
        text.append("[y]", style=f"bold {GREEN}")
        text.append(" to approve or ", style="")
        text.append("[n]", style=f"bold {RED}")
        text.append(" to deny\n")
        text.append("  Shortcut: ", style="")
        text.append("[Y]", style=f"bold {GREEN}")
        text.append(" approves ALL pending permissions\n\n")

        text.append("NAVIGATION\n", style=f"bold {YELLOW}")
        text.append("  [j/k]", style=f"bold {CYAN}")
        text.append("     Move cursor up/down\n")
        text.append("  [1-0]", style=f"bold {CYAN}")
        text.append("     Select agent by number\n")
        text.append("  [->]", style=f"bold {CYAN}")
        text.append("      Jump to agent's tmux window\n")
        text.append("  [d]", style=f"bold {CYAN}")
        text.append("       Cycle detail: normal/expanded/hidden\n\n")

        text.append("CANOPY EXTRAS\n", style=f"bold {YELLOW}")
        for k, d in (("T", "New session (Claude / Copilot / Antigravity)"),
                     ("B", "New session on a fresh git worktree"),
                     ("P", "Spawn a multi-agent team preset (~/.config/canopy/presets.yaml)"),
                     ("/", "Filter agents by project, branch, status, or kind"),
                     ("L", "Collab threads & active file claims"),
                     ("C", "Send /compact to the selected agent (Claude, Copilot, Antigravity; tmux)"),
                     ("E", "Nickname the selected agent (- clears)"),
                     ("G", "Group by terminal / parent folder")):
            text.append(f"  [{k}]", style=f"bold {CYAN}")
            text.append(f"       {d}\n")
        for k, d in (("M", "Message: type a prompt into the agent"),
                     ("H", "Cost history (7 days, per project)"),
                     ("U", "Daily budget for this folder (- clears)"),
                     ("K", "Kill selected agent (confirm)"),
                     ("Z", "Restart: kill + resume in the workspace"),
                     ("O", "Open the agent's folder in VS Code"),
                     ("\u2192", "Show agent on the stage (right pane)"),
                     ("A", "Move ALL agents into the workspace (instant switching)"),
                     ("Tab", "Focus the stage pane"),
                     ("Ctrl+Space", "Toggle dashboard \u2194 stage (also F2 / Ctrl+\\)"),
                     ("F3/F4", "From the stage: previous / next agent")):
            text.append(f"  [{k}]", style=f"bold {CYAN}")
            text.append(f"       {d}\n")
        text.append("  Pings: macOS notice when an agent finishes or needs you\n", style="dim")
        text.append("  Badges: STUCK / LOOP? on stalled agents, ! on CTX >= 80%\n\n", style="dim")

        text.append("SETTINGS\n", style=f"bold {YELLOW}")
        text.append("  [s]", style=f"bold {CYAN}")
        text.append("       Toggle sound notifications\n")
        text.append("  [!]", style=f"bold {CYAN}")
        text.append("       Toggle YOLO mode (auto-approve)\n\n")

        text.append("YOLO MODE & AUTO-APPROVE RULES\n", style=f"bold {YELLOW}")
        text.append("  Config: ", style="dim")
        text.append("~/.config/canopy/rules.yaml\n", style=f"{CYAN}")
        text.append("  YOLO auto-approves all tools (tmux-only)\n", style="")
        text.append("  ", style="")
        text.append("Deny rules \u2192 manual review", style=f"bold {RED}")
        text.append(", even in YOLO\n")
        text.append("  Rules: tools + optional regex pattern\n", style="")
        text.append("  First matching rule wins, default: ask\n\n", style="dim")

        text.append("TMUX MANAGEMENT\n", style=f"bold {YELLOW}")
        text.append("  [N]", style=f"bold {CYAN}")
        text.append("       Create new tmux window\n")
        text.append("  [R]", style=f"bold {CYAN}")
        text.append("       Open terminal tab for selected agent\n")
        text.append("  [X]", style=f"bold {CYAN}")
        text.append("       Kill selected agent's window\n")
        text.append("  [S/V]", style=f"bold {CYAN}")
        text.append("     Split window (horizontal/vertical)\n\n")

        text.append("Press ", style=f"dim {GREY}")
        text.append("[?]", style=f"bold {CYAN}")
        text.append(" or ", style=f"dim {GREY}")
        text.append("[Esc]", style=f"bold {CYAN}")
        text.append(" to close", style=f"dim {GREY}")

        with Vertical():
            yield Static(text)

    def on_key(self, event: Key) -> None:
        if event.key in ("escape", "question_mark"):
            self.dismiss(None)
            event.prevent_default()


def _set_tty_title(pid: int, title: str) -> None:
    """Set the terminal tab title for a process by writing to its tty.

    Claude Code overrides the tab title to "Claude Code", making tabs
    indistinguishable.  This stamps the project name so Ghostty's
    Window menu shows a unique title for ``activate_by_name`` to match.
    """
    import subprocess as _sp

    try:
        result = _sp.run(
            ["ps", "-p", str(pid), "-o", "tty="],
            capture_output=True, text=True, timeout=3,
        )
        tty = result.stdout.strip()
        if tty and tty != "??":
            if not tty.startswith("/dev/"):
                tty = f"/dev/{tty}"
            with open(tty, "w") as f:
                f.write(f"\033]0;{title}\033\\")
    except (OSError, _sp.TimeoutExpired):
        pass


class OrchestratorApp(App):
    """Canopy TUI Dashboard."""

    CSS_PATH = "app.tcss"
    TITLE = "Canopy"

    BINDINGS = [
        Binding("q", "quit", "Quit", show=False),
        Binding("d", "toggle_detail", "Detail", show=False),
        Binding("r", "refresh", "Refresh", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("right", "jump_to_agent", "Jump", show=False),
        Binding("enter", "jump_to_agent", "Jump", show=False),
    ]

    def __init__(self) -> None:
        super().__init__(ansi_color=True)
        self._manager = StateManager()
        from canopy.registry import SessionRegistry
        self._sessions = SessionRegistry()
        self._prev_states: dict[str, AgentStatus] = {}
        self._detail_visible = True
        self._detail_mode = "normal"  # "normal" | "expanded" | "hidden"
        self._focused_action: ActionItem | None = None
        self._action_items: list[ActionItem] = []
        self._has_ever_approved: bool = False
        self._hint_shown: bool = False
        self._anim_frame: int = 0
        self._prev_tool_counts: dict[str, int] = {}
        self._extended_history: dict[str, list[int]] = {}
        self._pending_deltas: dict[str, int] = {}
        self._telemetry_tick: int = 0
        self._rules_config: RulesConfig = RulesConfig()
        self._skip_warned: set[str] = set()  # session IDs already warned about no-tmux skip
        self._usage_tracker = None  # lazy-init UsageTracker
        self._usage_summary = None  # cached UsageSummary
        self._stuck = StuckDetector()
        self._names: dict[str, str] = load_names()
        self._ctx_alerted: set[str] = set()
        self._last_agents: list[AgentState] = []
        self._warp_paste_hint = False
        from canopy.features import Budgets, Ledger, TransitionPinger
        self._pending_stage: set[str] = set()
        self._pinger = TransitionPinger()
        self._ledger = Ledger()
        self._budgets = Budgets()

    def get_css_variables(self) -> dict[str, str]:
        from canopy.constants import THEME

        vars_ = super().get_css_variables()
        vars_.update({
            "cl-bg": THEME["bg"],
            "cl-border": THEME["border"],
            "cl-cyan": THEME["cyan"],
            "cl-accent": THEME["accent"],
            "cl-bright": THEME["bright"],
            "cl-hl": f"{THEME['accent']} 25%",
        })
        return vars_

    def compose(self) -> ComposeResult:
        yield HeaderBar(id="header-bar")
        with Horizontal(id="main-split"):
            with Vertical(id="list-pane") as lp:
                from canopy.constants import AGENT_ICONS
                legend = "  ".join(f"{g.strip()} {lbl}" for g, lbl, _ in AGENT_ICONS.values())
                lp.border_title = f"Agents  {legend}"
                yield ListHeader(id="list-header")
                yield SessionList(id="session-list")
            with Vertical(id="right-panel"):
                settings = SettingsPanel(id="settings-panel")
                settings.border_title = "Settings"
                yield settings
                detail = AgentDetail(id="detail-panel")
                detail.border_title = "Detail"
                yield detail
                telemetry = TelemetryPanel(id="telemetry-panel")
                telemetry.border_title = "Context & Activity"
                yield telemetry
                event_log = EventLog(id="event-log-panel")
                event_log.border_title = "Events"
                yield event_log
        from canopy.tui.questions import QuestionDock

        yield QuestionDock(self._type_into, id="question-dock")
        yield ContextFooter(id="context-footer")

    def on_resize(self, event) -> None:
        self._apply_responsive(event.size.width, event.size.height)

    def _apply_responsive(self, width: int, height: int) -> None:
        """Fit the layout to the terminal: drop panels as the window gets smaller."""
        screen = self.screen
        for cls, on in (
            ("-narrow", width < 100),
            ("-short", height < 34),
            ("-tight", height < 26),
            ("-tiny", height < 14 or width < 50),
        ):
            screen.set_class(on, cls)
        if width >= 100:
            screen.remove_class("-detail")

    def on_mount(self) -> None:
        import os
        from canopy.collab import DASH_PID_PATH
        from canopy.features import ensure_workspace_auto_resize

        try:
            DASH_PID_PATH.parent.mkdir(parents=True, exist_ok=True)
            DASH_PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
        except OSError:
            pass
        if os.environ.get("TMUX"):
            ensure_workspace_auto_resize()

        self._apply_responsive(self.size.width, self.size.height)
        self._refresh_timer = self.set_interval(0.5, self._poll_state)
        self._cleanup_timer = self.set_interval(30, self._run_cleanup)
        self._perm_check_timer = self.set_interval(5, self._check_stale_permissions)
        self._anim_timer = self.set_interval(ANIM_INTERVAL, self._tick_animation)
        from canopy.config import USAGE_POLL_INTERVAL

        self._usage_timer = self.set_interval(USAGE_POLL_INTERVAL, self._poll_usage)
        self._load_rules()
        self._run_cleanup()
        self._poll_state()
        self._poll_usage()
        self._apply_tmux_statusbar()

    def on_unmount(self) -> None:
        import os
        from canopy.collab import DASH_PID_PATH

        try:
            if DASH_PID_PATH.is_file() and DASH_PID_PATH.read_text(encoding="utf-8").strip() == str(os.getpid()):
                DASH_PID_PATH.unlink()
        except OSError:
            pass
        if getattr(self, "_quitting", False):
            from canopy.features import detach_workspace_if_dash
            detach_workspace_if_dash()

    async def action_quit(self) -> None:
        """Quit Canopy and detach the workspace tmux client back to the terminal."""
        self._quitting = True
        self.exit()

    def _load_rules(self) -> None:
        """Load auto-approve rules from config file."""
        self._rules_config = load_rules(RULES_PATH)
        settings = self.query_one("#settings-panel", SettingsPanel)
        settings.set_rules_count(len(self._rules_config.rules))
        settings.set_yolo(self._rules_config.yolo)
        if self._rules_config.sound:
            settings.toggle_sound()

    def _check_stale_permissions(self) -> None:
        """Reset WAITING_PERMISSION states stuck after denial (no Stop event)."""
        self._manager.reset_stale_permissions()

    def _run_cleanup(self) -> None:
        """Remove stale state files (no activity for 30+ minutes)."""
        removed = self._manager.cleanup_stale(max_age_seconds=1800)
        if removed:
            self.notify(f"Cleaned {removed} stale session(s)")

    def _tick_animation(self) -> None:
        """Global animation tick — advances spinners and pulses."""
        self._anim_frame += 1
        self.query_one("#session-list", SessionList).tick_animation(self._anim_frame)

    def _poll_state(self) -> None:
        agents = self._manager.scan()
        self._decorate_agents(agents)
        # Build action queue
        self._action_items = build_action_queue(agents)

        # Auto-approve/deny via rules engine (tmux-only)
        self._auto_evaluate_actions()

        # Update session list (agents + inline action hints)
        table = self.query_one("#session-list", SessionList)
        self._sessions.remember(agents)
        live_ids = {a.session_id for a in agents}
        table.update_agents(agents + self._sessions.ended(live_ids))
        table.update_actions(self._action_items)
        self._sync_questions(agents)
        self._drain_outbox(agents)
        self._tail_messages()

        # --- Event detection (BEFORE updating _prev_states and _prev_tool_counts) ---
        event_log = self.query_one("#event-log-panel", EventLog)
        for agent in agents:
            sid = agent.session_id
            old_status = self._prev_states.get(sid)
            if old_status is None:
                continue  # new agent, skip
            if old_status != agent.status:
                # Reset skip-warning when agent leaves WAITING_PERMISSION
                if old_status == AgentStatus.WAITING_PERMISSION:
                    self._skip_warned.discard(sid)
                # Status transition events
                if agent.status == AgentStatus.WORKING:
                    event_log.write_event(
                        agent.project_name, "\u25b6", agent.last_tool or "working", "green", kind=agent.agent
                    )
                elif agent.status == AgentStatus.IDLE:
                    event_log.write_event(agent.project_name, "\u25fc", "idle", "grey", kind=agent.agent)
                elif agent.status == AgentStatus.WAITING_PERMISSION:
                    summary_text = (agent.tool_request_summary or "")[:60]
                    event_log.write_event(
                        agent.project_name, "\u26a0", f"PERM: {summary_text}", "red", kind=agent.agent
                    )
                elif agent.status == AgentStatus.ERROR:
                    event_log.write_event(agent.project_name, "\u2717", "error", "pink", kind=agent.agent)
            # Tool usage (delta > 0 and status stayed WORKING)
            elif agent.status == AgentStatus.WORKING:
                delta = max(0, agent.tool_count - self._prev_tool_counts.get(sid, agent.tool_count))
                if delta > 0 and agent.last_tool:
                    event_log.write_event(agent.project_name, "\u2699", agent.last_tool, "cyan", kind=agent.agent)

        # --- Toast on state changes + sound alerts ---
        sound_status: AgentStatus | None = None
        current_states: dict[str, AgentStatus] = {}
        for agent in agents:
            current_states[agent.session_id] = agent.status
            old = self._prev_states.get(agent.session_id)
            if old is not None and old != agent.status:
                name = agent.project_name or agent.session_id[:12]
                from canopy.constants import STATUS_DISPLAY

                _, old_label, _ = STATUS_DISPLAY[old]
                _, new_label, _ = STATUS_DISPLAY[agent.status]
                severity = "warning" if agent.needs_attention else "information"
                self.notify(f"{name}: {old_label} \u2192 {new_label}", severity=severity)
                # Track highest-priority attention status for sound
                if agent.needs_attention and sound_status is None:
                    sound_status = agent.status
        self._prev_states = current_states

        # Play sound alert (once per poll cycle, highest priority)
        if sound_status and self.query_one("#settings-panel", SettingsPanel).sound_enabled:
            from canopy.notifications.sound import play_status_sound

            play_status_sound(sound_status)

        # --- Extended history update (bucketed) ---
        for agent in agents:
            sid = agent.session_id
            prev_tc = self._prev_tool_counts.get(sid, agent.tool_count)
            delta = max(0, agent.tool_count - prev_tc)
            self._prev_tool_counts[sid] = agent.tool_count
            self._pending_deltas[sid] = self._pending_deltas.get(sid, 0) + delta

        self._telemetry_tick += 1
        if self._telemetry_tick >= TELEMETRY_BUCKET_TICKS:
            self._telemetry_tick = 0
            for sid, accumulated in self._pending_deltas.items():
                hist = self._extended_history.setdefault(sid, [0] * TELEMETRY_HISTORY_LEN)
                hist.append(accumulated)
                if len(hist) > TELEMETRY_HISTORY_LEN:
                    self._extended_history[sid] = hist[-TELEMETRY_HISTORY_LEN:]
            self._pending_deltas.clear()

        # Cleanup dead sessions
        dead = set(self._extended_history) - {a.session_id for a in agents}
        for sid in dead:
            self._extended_history.pop(sid, None)
            self._prev_tool_counts.pop(sid, None)
            self._pending_deltas.pop(sid, None)
            self._skip_warned.discard(sid)

        # --- Update detail + telemetry if visible ---
        if self._detail_mode != "hidden":
            selected = table.get_selected_agent()
            detail_panel = self.query_one("#detail-panel", AgentDetail)
            # Set per-agent usage data before rendering
            if selected and self._usage_summary:
                session_usage = self._usage_summary.sessions.get(selected.session_id)
                detail_panel.set_usage(session_usage)
            else:
                detail_panel.set_usage(None)
            detail_panel.set_project_cost(self._folder_cost(selected) if selected else None)
            self._preview_tick = getattr(self, "_preview_tick", 0) + 1
            if self._preview_tick % 4 == 0 or getattr(self, "_preview_for", None) != (selected.session_id if selected else None):
                from canopy.features import tmux_preview
                self._preview_for = selected.session_id if selected else None
                self._preview_text = tmux_preview(selected) if selected else ""
            detail_panel.set_preview(getattr(self, "_preview_text", ""))
            detail_panel.show_agent(selected)
            selected_id = selected.session_id if selected else None
            self.query_one("#telemetry-panel", TelemetryPanel).update_agents(
                table.ordered_agents, selected_id, self._extended_history
            )

        # First-permission hint (one-time toast)
        has_perm = any(item.actionable for item in self._action_items)
        if has_perm and not self._has_ever_approved and not self._hint_shown:
            self._hint_shown = True
            self.notify(
                "Permission needed! Press letter (e.g. [a]) to select, "
                "then [y] to approve. [?] for help",
                severity="warning",
                timeout=8,
            )

        # Update footer context
        self._update_footer_mode()

    # ------------------------------------------------------------------
    # Question stack (agents asking the human something)
    # ------------------------------------------------------------------

    def _restore_list_focus(self) -> None:
        try:
            self.query_one("#session-list", SessionList).focus()
        except Exception:
            pass

    def _open_questions(self, force: bool = False) -> None:
        dock = self.query_one("#question-dock")
        if not dock.reveal(self._last_agents) and force:
            self.notify("No agent is waiting on a question")

    def _sync_questions(self, agents: list[AgentState]) -> None:
        self.query_one("#question-dock").sync(agents)

    def _drain_outbox(self, agents: list[AgentState]) -> None:
        """Deliver queued inter-agent messages written by sandboxed agents."""
        import json as _json
        import time as _time
        from canopy.collab import OUTBOX_DIR, log_message
        from canopy.deliver import type_into_tmux

        if not OUTBOX_DIR.is_dir():
            return
        by_id = {a.session_id: a for a in agents}
        now = _time.time()
        for path in sorted(OUTBOX_DIR.glob("*.json")):
            if path.name.startswith("."):
                continue
            try:
                item = _json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                continue
            if now - float(item.get("ts") or 0) > 60:
                path.unlink(missing_ok=True)
                continue
            target = by_id.get(item.get("target_id", ""))
            if target is None or target.ended:
                path.unlink(missing_ok=True)
                continue
            if target.status in (AgentStatus.WAITING_PERMISSION, AgentStatus.WAITING_ANSWER):
                continue
            if type_into_tmux(target, item.get("line", ""), True):
                if isinstance(item.get("rec"), dict):
                    log_message(item["rec"])
                path.unlink(missing_ok=True)

    def _tail_messages(self) -> None:
        """Show agent-to-agent messages (canopy send) in the Events panel."""
        import json as _json
        from canopy.collab import MESSAGES_PATH

        try:
            size = MESSAGES_PATH.stat().st_size
        except OSError:
            return
        off = getattr(self, "_msg_off", None)
        if off is None or size < off:
            self._msg_off = size   # start from "now"; don't replay old history
            return
        if size == off:
            return
        try:
            with MESSAGES_PATH.open() as f:
                f.seek(off)
                chunk = f.read()
        except OSError:
            return
        self._msg_off = size
        log = self.query_one("#event-log-panel", EventLog)
        for ln in chunk.splitlines():
            try:
                r = _json.loads(ln)
            except ValueError:
                continue
            log.write_event(f"{r.get('from')}\u2192{r.get('to')}", "\u2709", (r.get("text") or "")[:80], "cyan",
                            kind=str(r.get("from") or "").split(":")[0])

    def _decorate_agents(self, agents: list[AgentState]) -> None:
        """Apply nicknames and run the stuck/loop detector."""
        for a in agents:
            nick = self._names.get(a.session_id)
            if nick:
                a.orig_name = a.project_name
                a.project_name = nick
        self._last_agents = agents
        from canopy.notifications.macos import notify as mac_notify

        event_log = self.query_one("#event-log-panel", EventLog)
        for agent, flag, detail in self._stuck.update(agents):
            name = agent.project_name or agent.session_id[:12]
            event_log.write_event(name, "\u26a0", f"{flag} {detail}", "red", kind=agent.agent)
            self.notify(f"{name}: {flag} \u2014 {detail}", severity="error", timeout=10)
            mac_notify(f"Canopy \u2014 {name}", f"{flag}: {detail}", sound="Basso")

        # Mark agents with overlapping dirty files / conflicting claims
        import time as _time
        if _time.monotonic() - getattr(self, "_last_conflict_check", 0.0) >= 5.0:
            self._last_conflict_check = _time.monotonic()
            try:
                from canopy.collab import detect_conflicts
                self._conflict_ids = detect_conflicts(agents)
            except Exception:
                self._conflict_ids = set()
        for a in agents:
            if a.session_id in getattr(self, "_conflict_ids", ()) and not a.flag:
                a.flag = "CNFLT"
        if self._pending_stage:
            from canopy.features import find_pane_id, stage_pane
            for a in agents:
                pid = find_pane_id(a)
                if pid and pid in self._pending_stage:
                    self._pending_stage.discard(pid)
                    stage_pane(pid)
        for agent, kind, detail in self._pinger.update(agents):
            name = agent.project_name or agent.session_id[:12]
            icon = "\u2714" if kind == "finished" else "\u270b"
            event_log.write_event(name, icon, f"{kind}: {detail}", "green" if kind == "finished" else "yellow", kind=agent.agent)
            self.notify(f"{name} {kind} \u2014 {detail}", timeout=6)
            mac_notify(f"Canopy \u2014 {name} {kind}", detail,
                       sound="Glass" if kind == "finished" else "Ping")

    def _update_footer_mode(self) -> None:
        """Set the footer mode based on current state."""
        footer = self.query_one("#context-footer", ContextFooter)
        if self._focused_action:
            footer.set_mode("approval")
        elif self._action_items:
            footer.set_mode("actions")
        else:
            footer.set_mode("default")

    # ------------------------------------------------------------------
    # Auto-approve / YOLO
    # ------------------------------------------------------------------

    def _auto_evaluate_actions(self) -> None:
        """Run rules engine on WAITING_PERMISSION agents and auto-approve/deny."""
        event_log = self.query_one("#event-log-panel", EventLog)
        remaining: list[ActionItem] = []

        for item in self._action_items:
            if not item.actionable:
                remaining.append(item)
                continue

            agent = item.agent
            tool_name = agent.last_tool or ""
            tool_summary = agent.tool_request_summary or ""
            decision = evaluate(self._rules_config, tool_name, tool_summary)

            if decision == "ask":
                remaining.append(item)
                continue

            # Only auto-approve/deny agents in tmux sessions
            if not agent.tmux_window:
                if agent.session_id not in self._skip_warned:
                    self._skip_warned.add(agent.session_id)
                    name = agent.project_name or agent.session_id[:12]
                    event_log.write_event(name, "\u26a0", "skip auto-approve: no tmux", "yellow", kind=agent.agent)
                remaining.append(item)
                continue

            name = agent.project_name or agent.session_id[:12]

            # Safety re-poll before acting
            if not self._manager.verify_status(agent.session_id, AgentStatus.WAITING_PERMISSION):
                remaining.append(item)
                continue

            key = "y" if decision == "approve" else "n"
            if self._send_approval(agent, key):
                label = "auto-approved" if decision == "approve" else "auto-denied"
                icon = "\u2714" if decision == "approve" else "\u2718"
                color = "green" if decision == "approve" else "red"
                event_log.write_event(name, icon, f"{label}: {tool_name}", color, kind=agent.agent)
            else:
                remaining.append(item)

        self._action_items = remaining

    def _toggle_yolo(self) -> None:
        """Toggle YOLO mode on/off and persist to config."""
        self._rules_config.yolo = not self._rules_config.yolo
        yolo = self._rules_config.yolo
        self.query_one("#settings-panel", SettingsPanel).set_yolo(yolo)
        save_rules(self._rules_config, RULES_PATH)
        if yolo:
            self.notify("YOLO mode ON \u2014 auto-approve all (tmux only)", severity="warning")
        else:
            self.notify("YOLO mode OFF")

    # ------------------------------------------------------------------
    # Key dispatch
    # ------------------------------------------------------------------

    def on_key(self, event: Key) -> None:
        """Dynamic key dispatch: letters for actions, numbers for sessions."""
        if isinstance(self.focused, Input):
            return
        key = event.key

        # ! — toggle YOLO mode
        if key == "exclamation_mark":
            self._toggle_yolo()
            event.prevent_default()
            return

        # ? — help overlay
        if key == "question_mark":
            self.push_screen(HelpScreen())
            event.prevent_default()
            return

        # Esc — cancel focused action or clear agent filter
        if key == "escape":
            if self._focused_action:
                self._clear_focused_action()
                event.prevent_default()
                return
            sl = self.query_one("#session-list", SessionList)
            if sl.filter_query:
                sl.set_filter("")
                self._refresh_list_pane_title()
                self._poll_state()
                event.prevent_default()
                return

        # / — filter agents
        if key == "slash":
            self._prompt_filter()
            event.prevent_default()
            return

        # s — toggle sound notifications
        if key == "s":
            panel = self.query_one("#settings-panel", SettingsPanel)
            enabled = panel.toggle_sound()
            self._rules_config.sound = enabled
            save_rules(self._rules_config, RULES_PATH)
            self.notify(f"Sound {'ON' if enabled else 'OFF'}")
            event.prevent_default()
            return

        # Shift+T: new Claude session in a new Warp tab
        # Q — open the question stack
        if key == "Q":
            self._open_questions(force=True)
            event.prevent_default()
            return

        if key == "T":
            self._prompt_new_session()
            event.prevent_default()
            return
        if key == "P":
            self._prompt_preset()
            event.prevent_default()
            return

        # Shift+B: new Claude session on a fresh git worktree (new Warp tab)
        if key == "B":
            self._prompt_worktree()
            event.prevent_default()
            return

        # Shift+C: send /compact to the selected agent
        if key == "C":
            self._compact_selected()
            event.prevent_default()
            return

        if key == "M":
            self._prompt_message()
            event.prevent_default()
            return
        if key == "H":
            self.push_screen(HistoryScreen(self._ledger.report()))
            event.prevent_default()
            return
        if key == "L":
            self.push_screen(CollabThreadScreen())
            event.prevent_default()
            return
        if key == "U":
            self._prompt_budget()
            event.prevent_default()
            return
        if key == "K":
            self._prompt_kill()
            event.prevent_default()
            return
        if key == "tab":
            from canopy.features import focus_stage
            if focus_stage():
                event.prevent_default()
                return
        if key == "A":
            self._adopt_all()
            event.prevent_default()
            return
        if key == "O":
            self._open_in_vscode()
            event.prevent_default()
            return
        if key == "Z":
            self._restart_selected()
            event.prevent_default()
            return

        # Shift+E: give the selected agent a nickname
        if key == "E":
            self._rename_selected_agent()
            event.prevent_default()
            return

        # Shift+G: toggle grouping (terminal <-> parent folder)
        if key == "G":
            mode = self.query_one("#session-list", SessionList).toggle_group_mode()
            self._poll_state()
            self.notify(f"Grouping: {mode}")
            event.prevent_default()
            return

        # Shift+N: new tmux window
        if key == "N":
            self._prompt_new_window()
            event.prevent_default()
            return

        # Shift+S: split selected agent's window (horizontal)
        # Shift+V: split selected agent's window (vertical)
        if key == "S":
            self._split_agent_window(horizontal=True)
            event.prevent_default()
            return
        if key == "V":
            self._split_agent_window(horizontal=False)
            event.prevent_default()
            return

        # Shift+W: rename selected agent's tmux window
        if key == "W":
            self._rename_selected_window()
            event.prevent_default()
            return

        # Shift+X: kill selected agent's tmux window
        if key == "X":
            self._kill_agent_window()
            event.prevent_default()
            return

        # Shift+R: reattach — open iTerm tab to selected agent's tmux window
        if key == "R":
            self._reattach_agent_window()
            event.prevent_default()
            return

        # Shift+Y: batch approve all PERM
        if key == "Y":
            self._confirm_approve_all()
            event.prevent_default()
            return

        # y/n: approve/deny the focused action (or auto-select if single PERM)
        if key == "y":
            if self._focused_action:
                self._approve_action(self._focused_action)
            else:
                approvable = [i for i in self._action_items if i.actionable]
                if len(approvable) == 1:
                    self._approve_action(approvable[0])
                elif approvable:
                    self._focused_action = approvable[0]
                    self.query_one("#session-list", SessionList).set_action_focus(
                        approvable[0].letter
                    )
                    self._update_footer_mode()
                    name = approvable[0].agent.project_name or approvable[0].agent.session_id[:12]
                    self.notify(
                        f"Multiple PERMs — focused [{approvable[0].letter}] {name}. Press [y] again to approve, or select another."
                    )
                else:
                    return  # no PERM items, let fall through to a-z
            event.prevent_default()
            return
        if key == "n" and self._focused_action:
            self._deny_action(self._focused_action)
            event.prevent_default()
            return

        # a-z: select action by letter
        if len(key) == 1 and "a" <= key <= "z":
            action = self._get_action(key)
            if action:
                if action.actionable:
                    # PERM: focus the action for y/n
                    self._focused_action = action
                    self.query_one("#session-list", SessionList).set_action_focus(key)
                    self._update_footer_mode()
                    name = action.agent.project_name or action.agent.session_id[:12]
                    self.notify(f"Selected [{key}] {name} — press [y] approve / [n] deny")
                else:
                    # Non-actionable (ASK/ERR): jump directly
                    self._jump_to_session(action.agent)
                event.prevent_default()
                return

        # 0-9: jump to agent by row number
        if key.isdigit():
            num = int(key)
            self._select_agent_by_number(num)
            event.prevent_default()
            return

    # ------------------------------------------------------------------
    # Focus helpers
    # ------------------------------------------------------------------

    def _clear_focused_action(self) -> None:
        """Clear the focused action and reset footer/queue state."""
        self._focused_action = None
        self.query_one("#session-list", SessionList).clear_action_focus()
        self._update_footer_mode()

    def _get_action(self, letter: str) -> ActionItem | None:
        """Look up an action by its assigned letter."""
        for item in self._action_items:
            if item.letter == letter:
                return item
        return None

    # ------------------------------------------------------------------
    # Action handlers
    # ------------------------------------------------------------------

    def _approve_action(self, action: ActionItem) -> None:
        """Approve a permission request: verify status, then send 'y' + Enter."""
        agent = action.agent
        name = agent.project_name or agent.session_id[:12]

        # Safety re-poll
        if not self._manager.verify_status(agent.session_id, AgentStatus.WAITING_PERMISSION):
            self.notify(f"{name}: status changed, aborting approve", severity="warning")
            self._clear_focused_action()
            return

        if not self._send_approval(agent, "y"):
            return

        self._has_ever_approved = True
        self.notify(f"Approved: {name}")
        self.query_one("#event-log-panel", EventLog).write_event(
            name, "\u2714", "approved", "green"
        )
        self._clear_focused_action()

    def _deny_action(self, action: ActionItem) -> None:
        """Deny a permission request: verify status, then send 'n' + Enter."""
        agent = action.agent
        name = agent.project_name or agent.session_id[:12]

        # Safety re-poll
        if not self._manager.verify_status(agent.session_id, AgentStatus.WAITING_PERMISSION):
            self.notify(f"{name}: status changed, aborting deny", severity="warning")
            self._clear_focused_action()
            return

        if not self._send_approval(agent, "n"):
            return

        self._has_ever_approved = True
        self.notify(f"Denied: {name}")
        self.query_one("#event-log-panel", EventLog).write_event(name, "\u2718", "denied", "red")
        self._clear_focused_action()

    def _send_approval(self, agent: AgentState, key: str) -> bool:
        """Map agent to tmux window and send keystroke.

        Only uses tmux send-keys when the agent actually lives in a tmux
        pane (``tmux_window`` is set by the hook).  Falls back to jumping
        to the terminal tab so the user can approve/deny manually.
        Agents in unreachable terminals are blocked with a warning.
        """
        from canopy.tmux.navigator import jump_to_tab
        from canopy.tmux.session import TmuxSession

        name = agent.project_name or agent.session_id[:12]

        # Reachability check
        table = self.query_one("#session-list", SessionList)
        if not table.is_agent_reachable(agent):
            from canopy.tui.widgets.session_list import _agent_terminal_group

            remote = _agent_terminal_group(agent)
            local = table._local_terminal
            self.notify(f"Cannot reach {name} from {local} (agent in {remote})", severity="warning")
            return False

        # Only attempt tmux send-keys when the hook confirmed the agent
        # is inside a tmux pane (tmux_window is non-empty).  Without this
        # guard, cwd-based matching can send keystrokes to an unrelated
        # zsh pane that happens to share the same working directory.
        from canopy.features import find_pane_id as _fpi
        _pid = _fpi(agent)
        if _pid:
            import subprocess as _sp
            if _sp.run(["tmux", "send-keys", "-t", _pid, "-l", key], capture_output=True).returncode == 0:
                _sp.run(["tmux", "send-keys", "-t", _pid, "Enter"], capture_output=True)
                return True
        if agent.tmux_window:
            tmux = TmuxSession(session_name=agent.tmux_session or None)
            if tmux.is_available() and tmux.exists():
                window_target = agent.tmux_window_index or agent.tmux_window
                target = tmux.get_pane_target(window_target, agent.tmux_pane or "0")
                ok = tmux.send_keys(target, key, literal=True)
                if ok:
                    tmux.send_keys(target, "Enter")
                    return True
                self.notify(f"tmux send-keys failed for {name}", severity="warning")

        if (agent.term_program or "") == "WarpTerminal" and not agent.tmux_window:
            if self._type_into(agent, key):
                return True

        # Agent is not in tmux — switch to its terminal tab
        if jump_to_tab(agent):
            action = "approve" if key == "y" else "deny"
            self.notify(f"Switched to {name} — please {action} manually", severity="information")
            return True

        self.notify(f"No window/tab found for {name}", severity="error")
        return False

    def _confirm_approve_all(self) -> None:
        """Batch-approve all PERM action items."""
        approvable = [item for item in self._action_items if item.actionable]
        if not approvable:
            self.notify("No permission requests to approve", severity="information")
            return

        approved = 0
        for item in approvable:
            agent = item.agent
            if self._manager.verify_status(agent.session_id, AgentStatus.WAITING_PERMISSION):
                if self._send_approval(agent, "y"):
                    approved += 1

        self._has_ever_approved = True
        self.notify(f"Approved {approved}/{len(approvable)} permission requests")
        event_log = self.query_one("#event-log-panel", EventLog)
        event_log.write_event(
            "all", "\u2714", f"batch approved {approved}/{len(approvable)}", "green"
        )
        self._clear_focused_action()

    def _select_agent_by_number(self, num: int) -> None:
        """Select an agent by number key and optionally jump to its session."""
        table = self.query_one("#session-list", SessionList)
        agent = table.get_agent_by_number(num)
        if agent:
            # Move cursor to that row (accounts for separators)
            idx = num - 1 if num != 0 else 9
            table.move_cursor(row=idx)
            if self._detail_mode != "hidden":
                self.query_one("#detail-panel", AgentDetail).show_agent(agent)

    def _open_in_warp(self, agent: AgentState) -> bool:
        """Open a new Warp tab that resumes this exact Claude session."""
        if not agent.cwd or not agent.session_id or not agent.resume_command:
            return False
        return self._warp_launch(agent.cwd, agent.resume_command)

    def _warp_launch(self, cwd: str, command: str) -> bool:
        from canopy.features import spawn_window, workspace_exists

        self._spawned_ws = False
        if workspace_exists():
            pane = spawn_window(cwd, command)
            if pane:
                self._spawned_ws = True
                from canopy.features import focus_stage, stage_pane
                if stage_pane(pane):
                    focus_stage()
                self._warp_paste_hint = False
                return True
        import os as _os
        if _os.environ.get("TERM_PROGRAM") != "WarpTerminal":
            # Not Warp: open the tab with whatever terminal we are in (iTerm2, Terminal.app, ...)
            try:
                import shlex
                from canopy.extras import _in_tmux
                from canopy.terminal.detect import get_backend
                if get_backend().open_tab(f"cd {shlex.quote(cwd)} && {_in_tmux(cwd, command)}"):
                    self._warp_paste_hint = False
                    return True
            except Exception:
                pass
        res = warp_run(cwd, command)
        self._warp_paste_hint = res == "paste"
        return res is not None

    # ------------------------------------------------------------------
    # Spawn / worktree / compact / rename
    # ------------------------------------------------------------------

    def _default_folder(self) -> str:
        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        return agent.cwd if agent and agent.cwd else str(__import__("pathlib").Path.home())

    def _announce_warp(self, label: str) -> None:
        if getattr(self, "_spawned_ws", False):
            self.notify(f"{label}: started in the Canopy workspace \u2014 it will appear on the right")
            return
        if self._warp_paste_hint:
            self._warp_paste_hint = False
            self.notify(f"{label}: new Warp tab opened \u2014 press \u2318V then Enter "
                        "(grant Accessibility to Warp to automate this)")
        else:
            self.notify(f"{label}: started in a new Warp tab")

    def _pick_agent(self, title: str, then) -> None:
        """Ask which agent to start; call then(command, label) for an installed choice."""
        from canopy.agents import kind, launch_command

        def on_pick(key: str | None) -> None:
            if not key:
                return
            cmd = launch_command(key)
            if not cmd:
                k = kind(key)
                self.notify(f"{k.label} isn't installed ({k.install_hint})",
                            severity="error", timeout=10)
                return
            self._last_agent_kind = key
            then(cmd, kind(key).label)

        self.push_screen(
            AgentPickerScreen(title, getattr(self, "_last_agent_kind", "claude")), on_pick)

    def _refresh_list_pane_title(self) -> None:
        from canopy.constants import AGENT_ICONS
        lp = self.query_one("#list-pane")
        legend = "  ".join(f"{g.strip()} {lbl}" for g, lbl, _ in AGENT_ICONS.values())
        sl = self.query_one("#session-list", SessionList)
        if sl.filter_query:
            lp.border_title = f"Agents [filter: {sl.filter_query}]  {legend}"
        else:
            lp.border_title = f"Agents  {legend}"

    def _prompt_filter(self) -> None:
        sl = self.query_one("#session-list", SessionList)

        def on_done(value: str | None) -> None:
            sl.set_filter(value or "")
            self._refresh_list_pane_title()
            self._poll_state()

        self.push_screen(
            PromptScreen(
                "Filter agents (empty clears):",
                placeholder="project, branch, status, agent...",
                value=sl.filter_query,
            ),
            on_done,
        )

    def _prompt_preset(self) -> None:
        from pathlib import Path
        from canopy.features import spawn_preset

        def on_preset(name: str | None) -> None:
            if not name:
                return

            def on_folder(value: str | None) -> None:
                if not value:
                    return
                ok, msg = spawn_preset(name, str(Path(value).expanduser()))
                self.notify(msg, severity="information" if ok else "error", timeout=8)

            self.push_screen(
                PromptScreen(f"Preset '{name}' — project folder:", value=self._default_folder()),
                on_folder,
            )

        self.push_screen(PresetPickerScreen(), on_preset)

    def _prompt_new_session(self) -> None:
        self._pick_agent("New session \u2014 which agent?", self._prompt_new_session_folder)

    def _prompt_new_session_folder(self, command: str, label: str) -> None:
        from pathlib import Path

        def on_folder(value: str | None) -> None:
            if not value:
                return
            folder = Path(value).expanduser()
            if not folder.is_dir():
                self.notify(f"Not a folder: {folder}", severity="error")
                return
            if self._warp_launch(str(folder), command):
                self._announce_warp(f"{folder.name} ({label})")
            else:
                self.notify("Could not open Warp", severity="error")

        self.push_screen(
            PromptScreen(f"New {label} session \u2014 folder:", value=self._default_folder()),
            on_folder,
        )

    def _prompt_worktree(self) -> None:
        self._pick_agent("New worktree \u2014 which agent?", self._prompt_worktree_folder)

    def _prompt_worktree_folder(self, command: str, label: str) -> None:
        from pathlib import Path

        def on_branch(folder: Path, branch: str | None) -> None:
            if not branch:
                return
            path, msg = make_worktree(str(folder), branch)
            if not path:
                self.notify(f"git worktree failed: {msg}", severity="error", timeout=10)
                return
            if self._warp_launch(path, command):
                self._announce_warp(f"worktree {branch} ({label})")
            else:
                self.notify("Could not open Warp", severity="error")

        def on_folder(value: str | None) -> None:
            if not value:
                return
            folder = Path(value).expanduser()
            if not (folder / ".git").exists():
                self.notify(f"Not a git repo root: {folder}", severity="error")
                return
            self.push_screen(
                PromptScreen(f"Branch for new worktree of {folder.name}:", placeholder="feature/my-branch"),
                lambda b: on_branch(folder, b),
            )

        self.push_screen(
            PromptScreen("New worktree \u2014 repo folder:", value=self._default_folder()),
            on_folder,
        )

    def _focus_warp_agent(self, agent, name: str) -> bool:
        import subprocess as _sp
        import time
        from canopy.terminal.warp import focus_tab_by_titles, session_title_candidates

        sess = agent.tmux_session or ""
        from canopy.features import WORKSPACE, find_pane_id, pane_session
        _p = find_pane_id(agent)
        if _p and pane_session(_p) == WORKSPACE:
            _sp.run(["tmux", "kill-pane", "-t", _p], capture_output=True)
        elif sess.startswith("cl-"):
            # Make the Warp tab title exactly the tmux session name, then find it.
            _sp.run(["tmux", "set-option", "-t", sess, "set-titles", "on"], capture_output=True)
            _sp.run(["tmux", "set-option", "-t", sess, "set-titles-string", "#S"], capture_output=True)
            _sp.run(["tmux", "refresh-client", "-S"], capture_output=True)
            time.sleep(0.4)
            if focus_tab_by_titles([sess.lower()]):
                return True
            # No tab is showing it (closed/detached): open a new Warp tab attached to it.
            if _sp.run(["tmux", "has-session", "-t", sess], capture_output=True).returncode == 0:
                from canopy.extras import warp_run
                return warp_run(agent.cwd or ".", f"tmux attach -t {sess}", wrap=False) is not None
            return False
        return focus_tab_by_titles(session_title_candidates(agent.session_id))

    def _type_into(self, agent: AgentState, text: str, enter: bool = True) -> str | None:
        """Type *text* + Enter into the agent's terminal. Returns how, or None."""
        if agent.ended:
            return None
        from canopy.deliver import type_into_tmux

        if type_into_tmux(agent, text, enter):
            return "tmux"
        if (agent.term_program or "") == "WarpTerminal":
            name = agent.project_name or agent.session_id[:12]
            if self._focus_warp_agent(agent, name):
                import subprocess as _sp
                esc = text.replace("\\", "\\\\").replace('"', '\\"')
                r = _sp.run(["osascript", "-e",
                             'tell application "System Events" to tell process "Warp" to '
                             f'(keystroke "{esc}")', "-e", "delay 0.4",
                             "-e", 'tell application "System Events" to tell process "Warp" to key code 36'],
                            capture_output=True, timeout=10)
                if r.returncode == 0:
                    return "warp"
        return None

    @staticmethod
    def _is_vscode_extension_agent(agent) -> bool:
        import subprocess as _sp
        if not agent.pid:
            return False
        try:
            r = _sp.run(["ps", "-p", str(agent.pid), "-o", "command="],
                        capture_output=True, text=True, timeout=3)
        except (OSError, _sp.SubprocessError):
            return False
        return "anthropic.claude-code" in r.stdout and "/.vscode/extensions/" in r.stdout

    def _open_vscode_session(self, agent) -> None:
        import subprocess as _sp
        import time
        if agent.cwd:
            _sp.run(["open", "-a", "Visual Studio Code", agent.cwd], capture_output=True)
            time.sleep(0.6)
        _sp.run(["open", f"vscode://anthropic.claude-code/open?session={agent.session_id}"],
                capture_output=True)

    def _adopt_agent(self, agent, confirmed: bool = False, stage: bool = True) -> None:
        """Move a session from Warp/VS Code into the workspace: stop the original, resume in tmux."""
        import os
        import signal
        import time
        from canopy.features import spawn_window

        name = agent.project_name or agent.session_id[:12]
        if not agent.resume_command:
            self.notify(f"{name}: {agent.agent} sessions can't be resumed by id, so it "
                        "can't be moved into the workspace", severity="warning")
            return
        if agent.status == AgentStatus.WORKING and not confirmed:
            def on_result(v: str | None) -> None:
                if (v or "").strip().lower() == "y":
                    self._adopt_agent(agent, confirmed=True)
            self.push_screen(PromptScreen(
                f"{name} is working. Interrupt and move it? type y", "y"), on_result)
            return
        from canopy.features import find_pane_id as _fp
        # Copilot/Antigravity hooks run under a process shared by the whole editor/app
        # (`copilot-runtime`, `agy --hub`): never kill it. Only Claude sessions own their pid.
        if agent.agent == "claude" and agent.pid and not _fp(agent):  # only stop the original if no workspace copy exists
            try:
                os.kill(agent.pid, signal.SIGTERM)
                for _ in range(20):  # wait up to 3s for it to exit
                    time.sleep(0.15)
                    try:
                        os.kill(agent.pid, 0)
                    except OSError:
                        break
            except OSError:
                pass
        from canopy.features import find_pane_id, stage_pane
        existing = find_pane_id(agent)  # never start a second copy of the same session
        pane = existing or spawn_window(agent.cwd or ".", agent.resume_command)
        if pane:
            shown = stage and stage_pane(pane)
            if shown:
                from canopy.features import focus_stage
                focus_stage()
            self.notify(f"{name}: " + ("on the stage" if shown else "resumed in the workspace")
                        + ("" if agent.ended else
                           " (the old VS Code/Warp copy was closed; its 'exited 143' is expected)"))
        else:
            self.notify(f"Could not start {name} in the workspace", severity="error")

    def _adopt_all(self) -> None:
        """Move every non-tmux agent into the workspace so switching is instant."""
        from canopy.features import find_pane_id, workspace_exists

        if not workspace_exists():
            self.notify("Start the dashboard with `canopy` first", severity="warning")
            return
        todo = [a for a in self._last_agents if a.resume_command and not find_pane_id(a)]
        if not todo:
            self.notify("All agents are already in tmux")
            return
        busy = sum(1 for a in todo if a.status == AgentStatus.WORKING)

        def on_result(v: str | None) -> None:
            if (v or "").strip().lower() != "y":
                return
            for ag in todo:
                self._adopt_agent(ag, confirmed=True, stage=False)

        self.push_screen(PromptScreen(
            f"Move {len(todo)} agents into the workspace ({busy} working)? type y", "y"), on_result)

    def _open_in_vscode(self) -> None:
        import subprocess as _sp
        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        if not agent or not agent.cwd:
            self.notify("No agent selected", severity="warning")
            return
        r = _sp.run(["open", "-a", "Visual Studio Code", agent.cwd], capture_output=True)
        self.notify(f"Opened {agent.cwd} in VS Code" if r.returncode == 0 else "Could not open VS Code",
                    severity="information" if r.returncode == 0 else "error")

    def _prompt_message(self) -> None:
        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return
        name = agent.project_name or agent.session_id[:12]

        def on_result(text: str | None) -> None:
            if not text:
                return
            how = self._type_into(agent, text)
            if how:
                self.notify(f"Sent to {name} ({how})")
            else:
                import subprocess as _sp
                _sp.run(["pbcopy"], input=text, text=True, timeout=3)
                self.notify(f"{name}: can't type there \u2014 copied to clipboard", severity="warning")

        self.push_screen(PromptScreen(f"Message to {name}", "type a prompt, Enter to send"), on_result)

    def _prompt_budget(self) -> None:
        from pathlib import Path as _P
        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        if not agent or not agent.cwd:
            self.notify("No agent selected", severity="warning")
            return
        proj = _P(agent.cwd).name
        cur = self._budgets.data.get(proj)

        def on_result(v: str | None) -> None:
            if v is None or not v.strip():
                return
            if v.strip() == "-":
                self._budgets.set(proj, None)
                self.notify(f"{proj}: budget cleared")
                return
            try:
                self._budgets.set(proj, float(v.strip().lstrip("$")))
                self.notify(f"{proj}: daily budget ${float(v.strip().lstrip('$')):.2f}")
            except ValueError:
                self.notify("Enter a number, e.g. 25", severity="error")

        self.push_screen(PromptScreen(f"Daily budget for {proj} in $ (- clears)", "e.g. 25",
                                      value=f"{cur:g}" if cur else ""), on_result)

    def _prompt_kill(self) -> None:
        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return
        name = agent.project_name or agent.session_id[:12]
        if agent.ended:
            self._sessions.forget(agent.session_id)
            self.notify(f"{name}: removed from the remembered sessions")
            return

        def on_result(v: str | None) -> None:
            if (v or "").strip().lower() == "y":
                self._kill_agent(agent)

        self.push_screen(PromptScreen(f"Kill {name}? type y to confirm", "y"), on_result)

    def _kill_agent(self, agent: AgentState) -> bool:
        import os
        import signal
        import subprocess as _sp

        name = agent.project_name or agent.session_id[:12]
        sess = agent.tmux_session or ""
        if sess.startswith("cl-"):
            _sp.run(["tmux", "kill-session", "-t", sess], capture_output=True)
        elif agent.pid:
            try:
                os.kill(agent.pid, signal.SIGTERM)
            except OSError as e:
                self.notify(f"Could not kill {name}: {e}", severity="error")
                return False
        else:
            self.notify(f"{name}: no PID to kill", severity="warning")
            return False
        self.notify(f"Killed {name}")
        return True

    def _restart_selected(self) -> None:
        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return
        name = agent.project_name or agent.session_id[:12]
        if self._kill_agent(agent) and self._open_in_warp(agent):
            self._announce_warp(f"{name} (restarted)")

    def _compact_selected(self) -> None:
        """Send /compact to the selected agent (tmux agents only)."""
        from canopy.tmux.session import TmuxSession

        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return
        name = agent.project_name or agent.session_id[:12]
        cmd = agent.compact_command
        how = self._type_into(agent, cmd)
        if how:
            self.notify(f"{name}: sent {cmd} ({how})")
            return
        # Not in tmux (e.g. an editor panel): we cannot type into it. Copy for easy paste.
        import subprocess

        try:
            subprocess.run(["pbcopy"], input=cmd, text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            pass
        self.notify(f"{name} isn't in tmux \u2014 {cmd} copied to the clipboard. Paste it into the "
                    f"{agent.agent} chat, or press \u2192 to move the session into the workspace "
                    "so [C] can send it", severity="warning", timeout=10)

    def _rename_selected_agent(self) -> None:
        agent = self.query_one("#session-list", SessionList).get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return
        sid = agent.session_id
        original = agent.orig_name or agent.project_name

        def on_result(new_name: str | None) -> None:
            if new_name is None:
                return
            if new_name.strip() in ("-", "reset"):
                self._names.pop(sid, None)
                save_name(sid, "")
                self.notify("Nickname cleared")
            else:
                self._names[sid] = new_name.strip()
                save_name(sid, new_name.strip())
                self.notify(f"Renamed to '{new_name.strip()}'")
            self._poll_state()

        self.push_screen(PromptScreen(f"Nickname for {original} (- to clear):",
                                      value=agent.project_name), on_result)

    def _jump_to_session(self, agent: AgentState) -> None:
        """Jump to the terminal running the agent's Claude process.

        Two paths depending on how the agent is running:
        - **tmux**: ``select-window`` + ``select-pane`` (CC mode
          auto-switches the terminal tab), then bring terminal to front.
        - **plain terminal**: PID → tty → terminal tab activation.

        Dead processes are cleaned up inline so the user never lands
        on a stale tab.  Agents in unreachable terminals are blocked
        with a warning.
        """
        from canopy.tmux.navigator import (
            bring_terminal_to_front,
            jump_to_tab,
            jump_to_tmux_tab,
            pid_alive,
            select_tmux_pane,
        )
        from canopy.tmux.session import TmuxSession

        name = agent.project_name or agent.session_id[:12]

        if agent.ended:
            if not agent.resume_command:
                self.notify(f"{name}: can't be resumed by id", severity="warning")
                return
            if not workspace_exists_now():
                self.notify("Start the dashboard with `canopy` so sessions can open on the stage",
                            severity="warning", timeout=8)
                return
            self._adopt_agent(agent, confirmed=True)
            self._sessions.forget(agent.session_id)  # it is live again (under whatever id it gets)
            return

        # Any agent living in a tmux pane (any session): put it on the stage.
        from canopy.features import find_pane_id, stage_pane, workspace_exists
        pane = find_pane_id(agent)
        if pane:
            if stage_pane(pane):
                from canopy.features import focus_stage
                focus_stage()
                self.notify(f"{name} \u2192 stage")
            else:
                self.notify("Run the dashboard via `canopy` to use the stage", severity="warning")
            return

        import os as _os
        # Optional legacy behaviours (off by default)
        if _os.environ.get("CANOPY_VSCODE_JUMP") and self._is_vscode_extension_agent(agent):
            self._open_vscode_session(agent)
            self.notify(f"{name}: opened in VS Code")
            return
        if _os.environ.get("CANOPY_TAB_JUMP") and (agent.term_program or "") == "WarpTerminal":
            if self._focus_warp_agent(agent, name):
                self.notify(f"Jumped to {name}")
            else:
                self.notify(f"No Warp tab found for {name}", severity="warning")
            return

        # Everything else (Warp tab, VS Code panel/terminal): adopt it into the workspace.
        # (find_pane_id above already catches a previously adopted copy.)
        if not workspace_exists():
            self.notify("Start the dashboard with `canopy` so sessions can open on the stage",
                        severity="warning", timeout=8)
            return
        self._adopt_agent(agent)
        return

        # VS Code integrated-terminal agents can't be driven by tty/tmux, so
        # open a new Warp tab that resumes the exact same session instead.
        if (agent.term_program or "").lower() == "vscode" and not agent.tmux_window:
            if self._open_in_warp(agent):
                self._announce_warp(f"{name} (resumed)")
            else:
                self.notify(f"Could not open Warp for {name}", severity="warning")
            return

        # Warp agents: stamp a unique title on the agent's tty, then click the
        # matching tab in Warp's Window menu.
        if (agent.term_program or "") == "WarpTerminal" and not agent.tmux_window:
            if self._focus_warp_agent(agent, name):
                self.notify(f"Jumped to {name}")
            else:
                self.notify(f"No Warp tab found for {name}", severity="warning")
            return

        # Reachability check — can't jump to agent in a different terminal
        table = self.query_one("#session-list", SessionList)
        if not table.is_agent_reachable(agent):
            from canopy.tui.widgets.session_list import _agent_terminal_group

            remote = _agent_terminal_group(agent)
            local = table._local_terminal
            self.notify(f"Cannot reach {name} from {local} (agent in {remote})", severity="warning")
            return

        # Dead process check — remove stale state file immediately
        if agent.pid and not pid_alive(agent.pid):
            self._manager.remove_session(agent.session_id)
            self.notify(f"{name}: process dead, removed", severity="warning")
            return

        # tmux session: activate the terminal tab already showing the target
        # window.  Do NOT call select-window first — in a shared tmux session
        # (all tabs attached to the same session), select-window would switch
        # every client, including the canopy tab, to the target window.
        # If tab lookup fails (no client is currently viewing that window),
        # fall back to select-window as a last resort.
        if agent.tmux_window and agent.tmux_session and agent.tmux_session.startswith("cl-"):
            # Spawned by canopy in its own tmux session inside a Warp tab
            if self._focus_warp_agent(agent, name):
                self.notify(f"Jumped to {name}")
                return
        if agent.tmux_window:
            tmux = TmuxSession(session_name=agent.tmux_session or None)
            if jump_to_tmux_tab(tmux, agent.tmux_window):
                # select-pane without select-window: focuses the right pane
                # without the session-wide side-effect that breaks shared sessions.
                if agent.tmux_pane:
                    window_target = agent.tmux_window
                    tmux.run_command(
                        "select-pane", "-t",
                        f"{tmux.session}:{window_target}.{agent.tmux_pane}",
                        check=False,
                    )
                bring_terminal_to_front()
                self.notify(f"Jumped to {name}")
                return
            # Fallback: no tab found via tty/window mapping; use select-window.
            if select_tmux_pane(agent):
                bring_terminal_to_front()
                self.notify(f"Jumped to {name}")
                return

        # Plain terminal: PID → tty → tab
        if jump_to_tab(agent):
            self.notify(f"Jumped to {name}")
            return

        # Fallback: set terminal title via tty escape sequence, then match
        # by name in the Window menu (Ghostty).  Claude Code overrides the
        # tab title to "Claude Code", so we stamp a unique title (name + PID)
        # to distinguish multiple tabs with the same project.
        from canopy.terminal import get_backend
        backend = get_backend()
        if agent.pid:
            tab_title = f"{name} · {agent.pid}"
            _set_tty_title(agent.pid, tab_title)
            if backend.activate_by_name(tab_title):
                bring_terminal_to_front()
                self.notify(f"Jumped to {name}")
                return

        if not agent.pid:
            self.notify(f"{name}: no PID — restart session", severity="warning")
        else:
            self.notify(f"No tab found for {name}", severity="warning")

    def _apply_tmux_statusbar(self) -> None:
        """Apply canopy status bar options to an existing tmux session."""
        from canopy.tmux.session import TmuxSession

        tmux = TmuxSession()
        if tmux.is_available() and tmux.exists():
            tmux._apply_options()
            tmux._apply_keybindings()

    def _check_context_alerts(self) -> None:
        """Toast + macOS notification once when an agent's context crosses the threshold."""
        from canopy.constants import model_context_capacity
        from canopy.notifications.macos import notify as mac_notify

        if not self._usage_summary:
            return
        for a in self._last_agents:
            su = self._usage_summary.sessions.get(a.session_id)
            if su is None:
                continue
            pct = su.tokens.context_window_pct(model_context_capacity(su.model))
            if pct >= CTX_ALERT_PCT and a.session_id not in self._ctx_alerted:
                self._ctx_alerted.add(a.session_id)
                name = a.project_name or a.session_id[:12]
                self.notify(f"{name}: context {pct:.0f}% full \u2014 select it and press [C] to /compact",
                            severity="warning", timeout=10)
                mac_notify(f"Canopy \u2014 {name}", f"Context {pct:.0f}% full", sound="Ping")
            elif pct < CTX_ALERT_PCT - 10:
                self._ctx_alerted.discard(a.session_id)

    def _update_ledger(self) -> None:
        from pathlib import Path as _P
        from canopy.notifications.macos import notify as mac_notify

        if not self._usage_summary:
            return
        proj: dict[str, str] = {}
        for a in self._last_agents:
            su = self._usage_summary.sessions.get(a.session_id)
            if su is not None:
                key = _P(a.cwd).name if a.cwd else (a.orig_name or a.project_name)
                proj[a.session_id] = key
                self._ledger.add(a.session_id, key, su.cost)
        self._ledger.flush()
        for p, spent, cap in self._budgets.over(self._ledger, proj.values()):
            msg = f"{p}: ${spent:.2f} today, over your ${cap:.2f} budget"
            self.notify(msg, severity="error", timeout=10)
            mac_notify("Canopy \u2014 budget", msg, sound="Basso")

    def _folder_cost(self, agent: AgentState) -> tuple[float, int] | None:
        if not self._usage_summary or not agent.cwd:
            return None
        total, n = 0.0, 0
        for a in self._last_agents:
            if a.cwd == agent.cwd:
                su = self._usage_summary.sessions.get(a.session_id)
                total += su.cost if su else 0.0
                n += 1
        return (total, n)

    def _extra_quotas(self) -> dict:
        """Cached Antigravity / Copilot quota for agents that are installed or in use."""
        from canopy.agents import agy_path
        from canopy.quota import QuotaPoller

        if getattr(self, "_quota_poller", None) is None:
            self._quota_poller = QuotaPoller()
        seen = {a.agent for a in self._last_agents}
        out: dict = {}
        if "antigravity" in seen or agy_path():
            out["antigravity"] = self._quota_poller.get("antigravity")
        if "copilot" in seen or shutil.which("copilot"):
            out["copilot"] = self._quota_poller.get("copilot")
        return out

    def _poll_usage(self) -> None:
        """Poll Claude Code JSONL logs for token usage and cost data."""
        from canopy.usage.tracker import UsageTracker

        if self._usage_tracker is None:
            self._usage_tracker = UsageTracker()

        # Build list of active session JSONL paths from current agents
        # - Claude Code: ~/.claude/projects/<slug>/*.jsonl
        # - Copilot CLI: ~/.copilot/session-state/<session_id>/events.jsonl
        active_paths: list[str] = []
        try:
            agents = self._manager.scan()
            from canopy.usage.parser import CLAUDE_PROJECTS_DIR, COPILOT_SESSIONS_DIR

            for agent in agents:
                if agent.agent == "copilot" and COPILOT_SESSIONS_DIR.is_dir():
                    ev = COPILOT_SESSIONS_DIR / agent.session_id / "events.jsonl"
                    if ev.is_file():
                        active_paths.append(str(ev))
                elif CLAUDE_PROJECTS_DIR.is_dir() and agent.cwd:
                    # Claude Code uses the cwd path as project slug (with - replacing /)
                    slug = agent.cwd.replace("/", "-")
                    if slug.startswith("-"):
                        slug = slug[1:]  # strip leading dash
                    project_dir = CLAUDE_PROJECTS_DIR / slug
                    if project_dir.is_dir():
                        for jsonl in project_dir.glob("*.jsonl"):
                            active_paths.append(str(jsonl))
        except Exception:
            pass

        try:
            self._usage_summary = self._usage_tracker.poll(active_paths or None)
            from canopy.limits import load_limits

            hb = self.query_one("#header-bar", HeaderBar)
            limits = load_limits()
            hb.update_limits(limits)
            hb.update_quotas(self._extra_quotas())
            self._check_context_alerts()
            self._update_ledger()
            hb.update_usage(self._usage_summary)
            # Feed per-session usage to session list and telemetry panel
            sessions = self._usage_summary.sessions if self._usage_summary else {}
            self.query_one("#session-list", SessionList).set_usage_map(sessions)
            self.query_one("#telemetry-panel", TelemetryPanel).set_usage_map(sessions)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Tmux window / pane management
    # ------------------------------------------------------------------

    def _get_tmux(self, create: bool = False):
        """Return a TmuxSession if available, else None with a toast.

        When *create* is ``True``, a new detached session is created
        automatically if one doesn't exist yet.
        """
        from canopy.tmux.session import TmuxSession

        tmux = TmuxSession()
        if not tmux.is_available():
            self.notify("tmux not installed", severity="error")
            return None
        if not tmux.exists():
            if create:
                tmux._create_session()
                tmux._apply_options()
                tmux._apply_keybindings()
            else:
                self.notify("No tmux session — press [N] to create a window", severity="warning")
                return None
        return tmux

    def _open_tmux_tab(self, tmux, window: str, *, win_index: str | None = None) -> None:
        """Open a terminal tab attached to a specific tmux window.

        Creates a linked session grouped with the main session and pinned
        to *window*.  Commands are run sequentially: kill stale session,
        create a new detached linked session, select the target window,
        set ``destroy-unattached`` via a client-attached hook, then
        ``exec`` into ``tmux attach``.  A background monitor polls for
        the linked session and cleans up the tmux window when the tab
        is closed.
        """
        import shlex

        session = tmux.session
        linked = f"{session}-{window}"
        q_linked = shlex.quote(linked)
        q_session = shlex.quote(session)
        q_window = shlex.quote(window)
        # Prefer index for select-window — immune to automatic-rename
        q_win_target = shlex.quote(win_index) if win_index else q_window
        # Background monitor approach:
        # 1. Spawn a HUP-immune subshell that polls for the linked session
        # 2. exec replaces the shell with the tmux client
        # 3. When Cmd+W closes the tab → tmux client exits →
        #    destroy-unattached kills linked session →
        #    monitor detects it → kill-window cleans up the tmux window
        cmd = (
            f"tmux kill-session -t {q_linked} 2>/dev/null; "
            f"sleep 0.2; "
            f"tmux new-session -d -t {q_session} -s {q_linked}; "
            f"tmux select-window -t {q_linked}:{q_win_target}; "
            f"tmux set-option -t {q_linked} set-titles on; "
            f"tmux set-option -t {q_linked} set-titles-string {q_window}; "
            f"tmux set-hook -t {q_linked} client-attached "
            f"'set-option destroy-unattached on'; "
            f"(trap '' HUP; while tmux has-session -t {q_linked} 2>/dev/null; "
            f"do sleep 1; done; "
            f"tmux kill-window -t {q_session}:{q_window} 2>/dev/null) & "
            f"exec tmux attach-session -t {q_linked}"
        )

        from canopy.terminal import get_backend

        backend = get_backend()
        if not backend.open_tab(cmd, title=window):
            # Terminal can't open tabs (e.g. Ghostty) — just switch to the
            # window inside the existing tmux session and bring terminal forward.
            tmux.select_window(window)
            backend.bring_to_front()

    _WINDOW_NAMES = [
        "cobra", "falcon", "phoenix", "titan", "nova", "viper", "storm",
        "raven", "blaze", "ghost", "wolf", "hawk", "lynx", "bolt", "apex",
        "onyx", "pulse", "spark", "drift", "shade", "frost", "ember",
        "comet", "flare", "surge", "vapor", "orbit", "prism", "quest",
        "rebel", "sonic", "turbo", "zen", "neon", "echo", "helix",
    ]

    def _pick_window_name(self, existing: list[str]) -> str:
        """Pick a random fun name that isn't already used."""
        import random

        available = [n for n in self._WINDOW_NAMES if n not in existing]
        if available:
            return random.choice(available)
        # Fallback: append number
        return f"win-{len(existing) + 1}"

    def _prompt_new_window(self) -> None:
        """Create a new tmux window with an auto-generated name."""
        from canopy.tmux.session import TmuxSession

        tmux = TmuxSession()
        if not tmux.is_available():
            self.notify("tmux not installed", severity="error")
            return

        if not tmux.exists():
            existing: list[str] = []
            name = self._pick_window_name(existing)
            tmux.run_command(
                "new-session",
                "-d",
                "-s",
                tmux.session,
                "-n",
                name,
            )
            tmux._apply_options()
            tmux._apply_keybindings()
        else:
            existing = [w["name"] for w in tmux.list_windows()]
            name = self._pick_window_name(existing)
            tmux.add_window(name)

        # Resolve window index — more robust than name which tmux may rename
        win_index = None
        for w in tmux.list_windows():
            if w["name"] == name:
                win_index = w["index"]
                break
        if win_index is None:
            self.notify(f"Failed to create window: {name}", severity="error")
            return
        self._open_tmux_tab(tmux, name, win_index=win_index)
        self.notify(f"Opened window: {name}")

    def _split_agent_window(self, horizontal: bool) -> None:
        """Split the selected agent's tmux window."""
        tmux = self._get_tmux()
        if not tmux:
            return

        table = self.query_one("#session-list", SessionList)
        agent = table.get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return

        from canopy.tmux.navigator import map_agent_to_window

        window = map_agent_to_window(agent, tmux)
        if not window:
            self.notify(f"No tmux window for {agent.project_name}", severity="warning")
            return

        direction = "horizontal" if horizontal else "vertical"
        if tmux.split_window(window, horizontal=horizontal, cwd=agent.cwd or None):
            self.notify(f"Split {agent.project_name} ({direction})")
        else:
            self.notify(f"Failed to split {agent.project_name}", severity="error")

    def _kill_agent_window(self) -> None:
        """Kill the selected agent's tmux window (and processes inside it)."""
        tmux = self._get_tmux()
        if not tmux:
            return

        table = self.query_one("#session-list", SessionList)
        agent = table.get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return

        from canopy.tmux.navigator import map_agent_to_window

        window = map_agent_to_window(agent, tmux)
        if not window:
            self.notify(f"No tmux window for {agent.project_name}", severity="warning")
            return

        name = agent.project_name or agent.session_id[:12]
        result = tmux.run_command(
            "kill-window",
            "-t",
            f"{tmux.session}:{window}",
            check=False,
        )
        if result.returncode == 0:
            self.notify(f"Killed window: {name}")
        else:
            self.notify(f"Failed to kill {name}", severity="error")

    def _rename_selected_window(self) -> None:
        """Prompt for a new name and rename the selected agent's tmux window."""
        tmux = self._get_tmux()
        if not tmux:
            return

        table = self.query_one("#session-list", SessionList)
        agent = table.get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return

        from canopy.tmux.navigator import map_agent_to_window

        window = map_agent_to_window(agent, tmux)
        if not window:
            self.notify(f"No tmux window for {agent.project_name}", severity="warning")
            return

        def on_result(new_name: str | None) -> None:
            if not new_name:
                return
            if tmux.rename_window(window, new_name):
                self.notify(f"Renamed to '{new_name}'")
            else:
                self.notify("Rename failed", severity="error")

        self.push_screen(PromptScreen("Rename window:", placeholder=window), on_result)

    def _reattach_agent_window(self) -> None:
        """Open an iTerm tab attached to the selected agent's tmux window."""
        tmux = self._get_tmux()
        if not tmux:
            return

        table = self.query_one("#session-list", SessionList)
        agent = table.get_selected_agent()
        if not agent:
            self.notify("No agent selected", severity="warning")
            return

        from canopy.tmux.navigator import map_agent_to_window

        window = map_agent_to_window(agent, tmux)
        if not window:
            self.notify(f"No tmux window for {agent.project_name}", severity="warning")
            return

        name = agent.project_name or agent.session_id[:12]
        self._open_tmux_tab(tmux, window)
        self.notify(f"Reattached: {name}")

    # ------------------------------------------------------------------
    # Standard actions
    # ------------------------------------------------------------------

    def on_session_list_agent_highlighted(self, event: SessionList.AgentHighlighted) -> None:
        """Update detail panel when cursor moves to a new agent."""
        if self._detail_mode != "hidden":
            self.query_one("#detail-panel", AgentDetail).show_agent(event.agent)

    def action_toggle_detail(self) -> None:
        """Cycle right panel: normal -> expanded -> hidden -> normal."""
        if self.screen.has_class("-narrow"):   # too narrow for two columns: swap list and detail
            self.screen.toggle_class("-detail")
            return
        panel = self.query_one("#right-panel", Vertical)

        if self._detail_mode == "normal":
            self._detail_mode = "expanded"
        elif self._detail_mode == "expanded":
            self._detail_mode = "hidden"
        else:
            self._detail_mode = "normal"

        self._detail_visible = self._detail_mode != "hidden"
        self._apply_detail_mode(panel)

    def _apply_detail_mode(self, panel) -> None:
        """Apply CSS classes and content based on current detail mode."""
        panel.remove_class("expanded", "detail-hidden")

        if self._detail_mode == "expanded":
            panel.add_class("expanded")
        elif self._detail_mode == "hidden":
            panel.add_class("detail-hidden")

        if self._detail_mode != "hidden":
            table = self.query_one("#session-list", SessionList)
            agent = table.get_selected_agent()
            self.query_one("#detail-panel", AgentDetail).show_agent(agent)
        else:
            self.query_one("#detail-panel", AgentDetail).show_agent(None)

    def action_jump_to_agent(self) -> None:
        """Jump to the selected agent's tmux window."""
        table = self.query_one("#session-list", SessionList)
        agent = table.get_selected_agent()
        if agent:
            self._jump_to_session(agent)

    def action_refresh(self) -> None:
        self._poll_state()
        self.notify("Refreshed")

    def action_cursor_down(self) -> None:
        self.query_one("#session-list", SessionList).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one("#session-list", SessionList).action_cursor_up()


def run_dashboard() -> None:
    """Entry point to launch the dashboard."""
    import sys

    if sys.stdout.isatty():
        # Terminal tab/window title with an icon (Warp, iTerm, Ghostty, ...)
        sys.stdout.write("\033]0;\u25b2 canopy\033\\")
        sys.stdout.flush()
    app = OrchestratorApp()
    app.run()
