"""Question stack: every agent that is asking the human something, answerable in one place."""
from __future__ import annotations

from typing import Callable

from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Input, Label, Static

from canopy.constants import AgentStatus
from canopy.state.models import AgentState

# send(agent, text, enter) -> how it was delivered, or None if it could not be
Sender = Callable[[AgentState, str, bool], "str | None"]


def question_key(a: AgentState) -> str:
    q = a.question or {}
    return f"{a.session_id}|{q.get('text') or a.notification_message or ''}|{a.last_event_time}"


def waiting_questions(agents: list[AgentState]) -> list[AgentState]:
    return [a for a in agents if a.status == AgentStatus.WAITING_ANSWER and not a.ended]


def _text(a: AgentState) -> str:
    q = a.question or {}
    return q.get("text") or a.notification_message or "(the agent is waiting for your input)"


class QuestionCard(Vertical):
    def __init__(self, agent: AgentState, key: str) -> None:
        super().__init__(classes="qcard")
        self.agent = agent
        self.key = key

    def compose(self) -> ComposeResult:
        a, q = self.agent, self.agent.question or {}
        tag = {"copilot": "COPILOT", "antigravity": "AGY"}.get(a.agent, "CLAUDE")
        where = a.project_name or a.session_id[:12]
        branch = f" · {a.git_branch}" if a.git_branch else ""
        yield Static(f"[b]\\[{tag}] {where}[/b][dim]{branch}[/dim]", classes="qhead", markup=True)
        yield Static(_text(a), classes="qtext", markup=False)
        opts = q.get("options") or []
        if opts:
            yield Static("\n".join(f"  {i}. {o}" for i, o in enumerate(opts, 1)), classes="qopts", markup=False)
        more = q.get("more") or 0
        if more:
            yield Static(f"(+{more} more question(s) after this one)", classes="qmore", markup=False)
        hint = "number picks an option, or type an answer · Enter sends" if opts else "type your answer · Enter sends"
        yield Input(placeholder=hint, classes="qinput")

    def input(self) -> Input:
        return self.query_one(Input)


class QuestionScreen(ModalScreen[None]):
    DEFAULT_CSS = """
    QuestionScreen { align: center middle; }
    QuestionScreen > Vertical { width: 90%; max-width: 110; height: auto; max-height: 90%;
        border: round $warning; padding: 1 2; background: $surface; }
    QuestionScreen #q-title { text-style: bold; color: $warning; margin-bottom: 1; }
    QuestionScreen #q-stack { height: auto; max-height: 100%; }
    QuestionScreen .qcard { height: auto; border: round $primary 50%; padding: 0 1; margin-bottom: 1; }
    QuestionScreen .qhead { margin-bottom: 0; }
    QuestionScreen .qopts { color: $text-muted; }
    QuestionScreen .qmore { color: $text-muted; }
    QuestionScreen .qinput { margin-top: 0; }
    QuestionScreen #q-hint { color: $text-muted; margin-top: 1; }
    """

    def __init__(self, send: Sender) -> None:
        super().__init__()
        self._send = send
        self._cards: dict[str, QuestionCard] = {}   # session_id -> card
        self._answered: set[str] = set()
        self.seen: set[str] = set()                 # question keys that were shown

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("", id="q-title")
            yield VerticalScroll(id="q-stack")
            yield Label("Tab/↓↑ next question · Esc hide (Q reopens)", id="q-hint")

    def on_mount(self) -> None:
        self.sync(getattr(self.app, "_last_agents", []))

    # -- keeping the stack in step with live state --------------------------------------------
    def sync(self, agents: list[AgentState]) -> None:
        if not self.is_attached:
            return
        stack = self.query_one("#q-stack", VerticalScroll)
        live = {a.session_id: a for a in waiting_questions(agents)}
        for sid in list(self._cards):
            card = self._cards[sid]
            a = live.get(sid)
            if a is None or question_key(a) != card.key:   # answered elsewhere / new question
                card.remove()
                del self._cards[sid]
        newest: QuestionCard | None = None
        for sid, a in live.items():
            key = question_key(a)
            if sid in self._cards or key in self._answered:
                continue
            card = QuestionCard(a, key)
            self._cards[sid] = card
            self.seen.add(key)
            stack.mount(card)
            newest = card
        n = len(self._cards)
        self.query_one("#q-title", Label).update(
            f"{n} question{'s' if n != 1 else ''} waiting for you" if n else "No questions waiting")
        if not self._cards and not newest:
            self.dismiss(None)
            return
        if newest is not None:
            focused = self.focused
            typing = isinstance(focused, Input) and bool(focused.value)
            if not typing:   # pull the cursor to the newest question unless you're mid-answer
                self.call_after_refresh(self._focus_card, newest)

    def _focus_card(self, card: QuestionCard) -> None:
        if card.is_attached:
            card.input().focus()
            card.scroll_visible()

    # -- answering ---------------------------------------------------------------------------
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
            self.app.notify(f"Couldn't type into {a.project_name or a.session_id[:12]} — "
                            "open its terminal and answer there", severity="warning")
            return
        self._answered.add(card.key)
        self._cards.pop(a.session_id, None)
        nxt = next(iter(self._cards.values()), None)
        card.remove()
        if nxt is not None:
            self.call_after_refresh(self._focus_card, nxt)
        else:
            self.dismiss(None)

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            self.dismiss(None)
            event.stop()
        elif event.key in ("down", "up"):
            (self.focus_next if event.key == "down" else self.focus_previous)()
            event.stop()
