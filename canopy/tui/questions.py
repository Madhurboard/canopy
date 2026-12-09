"""Question stack: bottom-docked overlay for agents actively asking the user."""
from __future__ import annotations

from typing import Callable

from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.events import Key
from textual.widgets import Input, Label, Static

from canopy.constants import AgentStatus
from canopy.state.models import AgentState

# send(agent, text, enter) -> how it was delivered, or None if it could not be
Sender = Callable[[AgentState, str, bool], "str | None"]

_IDLE_MESSAGES = {
    "claude is waiting for your input",
    "waiting for your input",
    "waiting for input",
}


def question_key(a: AgentState) -> str:
    q = a.question or {}
    return f"{a.session_id}|{q.get('text') or a.notification_message or ''}|{a.last_event_time}"


def _raw_question_text(a: AgentState) -> str:
    q = a.question or {}
    return str(q.get("text") or a.notification_message or "").strip()


def waiting_questions(agents: list[AgentState]) -> list[AgentState]:
    out: list[AgentState] = []
    for a in agents:
        if a.status != AgentStatus.WAITING_ANSWER or a.ended:
            continue
        txt = _raw_question_text(a)
        if not txt or txt.lower() in _IDLE_MESSAGES:
            continue
        out.append(a)
    return out


def _text(a: AgentState) -> str:
    return _raw_question_text(a) or "(the agent is waiting for your input)"


class QuestionCard(Vertical):
    def __init__(self, agent: AgentState, key: str) -> None:
        super().__init__(classes="qcard")
        self.agent = agent
        self.key = key

    def compose(self) -> ComposeResult:
        a, q = self.agent, self.agent.question or {}
        tag = {"copilot": "COPILOT", "antigravity": "AGY"}.get(a.agent, "CLAUDE")
        where = a.project_name or a.session_id[:12]
        branch = f" \u00b7 {a.git_branch}" if a.git_branch else ""
        yield Static(f"[b]\\[{tag}] {where}[/b][dim]{branch}[/dim]  {_text(a)[:400]}", classes="qtext", markup=True)
        opts = q.get("options") or []
        if opts:
            yield Static("   ".join(f"[b]{i}[/b] {o}" for i, o in enumerate(opts, 1)), classes="qopts", markup=True)
        more = q.get("more") or 0
        hint = "number picks an option, or type an answer \u00b7 Enter sends" if opts else "type your answer \u00b7 Enter sends"
        if more:
            hint += f"  (+{more} more after this)"
        yield Input(placeholder=hint, classes="qinput")

    def input(self) -> Input:
        return self.query_one(Input)


class QuestionDock(VerticalScroll):
    """Bottom-docked stack of pending questions. Hidden when there are none."""

    DEFAULT_CSS = """
    QuestionDock { display: none; height: auto; max-height: 45%; border-top: heavy $warning;
        padding: 0 1; background: $surface; }
    QuestionDock.-open { display: block; }
    QuestionDock .qcard { height: auto; margin-bottom: 0; }
    QuestionDock .qopts { color: $text-muted; }
    QuestionDock .qinput { height: 3; }
    """

    def __init__(self, send: Sender, **kw) -> None:
        super().__init__(**kw)
        self._send = send
        self._cards: dict[str, QuestionCard] = {}   # session_id -> card
        self._answered: set[str] = set()
        self._hidden: set[str] = set()              # keys dismissed with Esc

    def _refresh_title(self) -> None:
        n = len(self._cards)
        self.border_title = f"{n} question{'s' if n != 1 else ''} waiting \u2014 Esc hides \u00b7 Q reopens" if n else ""
        self.set_class(bool(self._cards), "-open")

    def sync(self, agents: list[AgentState]) -> None:
        live = {a.session_id: a for a in waiting_questions(agents)}
        for sid in list(self._cards):
            card = self._cards[sid]
            a = live.get(sid)
            if a is None or question_key(a) != card.key:
                card.remove()
                del self._cards[sid]
        newest: QuestionCard | None = None
        for sid, a in live.items():
            key = question_key(a)
            if sid in self._cards or key in self._answered or key in self._hidden:
                continue
            card = QuestionCard(a, key)
            self._cards[sid] = card
            self.mount(card)
            newest = card
        self._refresh_title()
        if newest is not None:
            focused = self.app.focused
            typing = isinstance(focused, Input) and bool(focused.value)
            if not typing:   # pull the cursor to the newest question unless you're mid-answer
                self.call_after_refresh(self._focus_card, newest)
        elif not self._cards and self.has_focus_within:
            self.app.set_focus(None)

    def reveal(self, agents: list[AgentState]) -> bool:
        """Bring back questions hidden with Esc; returns False if nothing is waiting."""
        self._hidden.clear()
        self.sync(agents)
        first = next(iter(self._cards.values()), None)
        if first is not None:
            self.call_after_refresh(self._focus_card, first)
        return first is not None

    def _focus_card(self, card: QuestionCard) -> None:
        if card.is_attached:
            card.input().focus()
            card.scroll_visible()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        card = next((c for c in self._cards.values() if c.input() is event.input), None)
        text = event.value.strip()
        if card is None or not text:
            return
        a = card.agent
        opts = (a.question or {}).get("options") or []
        is_pick = bool(opts) and text.isdigit() and 1 <= int(text) <= len(opts)
        # Option pickers select on the digit alone; free text needs Enter.
        how = self._send(a, text, not (is_pick and a.agent == "claude"))
        if how is None:
            self.app.notify(f"Couldn't type into {a.project_name or a.session_id[:12]} \u2014 "
                            "open its terminal and answer there", severity="warning")
            return
        self._answered.add(card.key)
        self._cards.pop(a.session_id, None)
        card.remove()
        self._refresh_title()
        nxt = next(iter(self._cards.values()), None)
        if nxt is not None:
            self.call_after_refresh(self._focus_card, nxt)
        else:
            self.app.set_focus(None)

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            self._hidden |= {c.key for c in self._cards.values()}
            for c in self._cards.values():
                c.remove()
            self._cards.clear()
            self._refresh_title()
            self.app._restore_list_focus()
            event.stop()
        elif event.key in ("down", "up"):
            (self.screen.focus_next if event.key == "down" else self.screen.focus_previous)()
            event.stop()
