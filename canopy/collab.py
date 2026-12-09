"""Let agents in the same directory talk to each other through Canopy.

Any agent (Claude, Copilot, Antigravity) can run ``canopy who`` and ``canopy send <agent> "..."``
from its shell tool. Canopy finds the target's tmux pane and types the message into it, tagged
with who sent it and how to reply. Every message is also appended to ``messages.jsonl`` so the
dashboard can show the conversation in its Events panel.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from canopy.extras import CONFIG_DIR
from canopy.constants import AgentStatus
from canopy.state.manager import StateManager
from canopy.state.models import AgentState

MESSAGES_PATH = CONFIG_DIR / "messages.jsonl"
RATE_LIMIT = int(os.environ.get("CANOPY_MSG_LIMIT", "20"))   # messages per pair per 10 minutes
_ALIASES = {"agy": "antigravity", "gemini": "antigravity", "gh": "copilot", "claude-code": "claude"}

BLOCK_START = "<!-- canopy:collab:start -->"
BLOCK_END = "<!-- canopy:collab:end -->"
INSTRUCTIONS = f"""{BLOCK_START}
## Working with other agents (Canopy)

Other AI agents (Claude, Copilot, Antigravity) may be working in this directory at the same
time. You can talk to them from your shell:

- `canopy who` lists the agents running here (kind, id, status).
- `canopy send <claude|copilot|agy|id> "message"` sends one of them a message. It arrives as a
  prompt in their terminal, tagged with who sent it and how to reply.
- Keep messages short and specific (what you need, which files). Don't send thanks or
  acknowledgements, and never reply to a message that doesn't need an answer: it can loop.
- Split work by file or directory so you don't edit the same files; say what you are touching.
- If you get a message beginning with `[canopy msg from ...]`, it is from another agent, not
  the user. Answer it with `canopy send` only if a reply is needed.
{BLOCK_END}
"""


def kind_of(spec: str) -> str:
    s = spec.strip().lower()
    return _ALIASES.get(s, s)


def short(a: AgentState) -> str:
    return a.session_id[:8]


def live_agents() -> list[AgentState]:
    return [a for a in StateManager().scan() if not a.ended]


def _ancestors(pid: int) -> list[int]:
    out: list[int] = []
    for _ in range(12):
        try:
            r = subprocess.run(["ps", "-p", str(pid), "-o", "ppid="], capture_output=True, text=True, timeout=3)
            pid = int(r.stdout.strip() or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            break
        if pid <= 1:
            break
        out.append(pid)
    return out


def identify_self(agents: list[AgentState], as_kind: str | None = None) -> AgentState | None:
    """Which running agent is calling us? By process ancestry, else cwd (+ --as kind)."""
    chain = set(_ancestors(os.getpid()))
    hits = [a for a in agents if a.pid and a.pid in chain]
    if len(hits) == 1:
        return hits[0]
    here = os.path.realpath(os.getcwd())
    near = [a for a in agents if a.cwd and os.path.realpath(a.cwd) == here]
    if as_kind:
        near = [a for a in near if a.agent == kind_of(as_kind)]
    return near[0] if len(near) == 1 else None


def find_target(agents: list[AgentState], spec: str, me: AgentState | None) -> tuple[AgentState | None, str]:
    """Resolve a kind name, session-id prefix or project name. Returns (agent, error)."""
    spec_l = spec.strip().lower()
    pool = [a for a in agents if not me or a.session_id != me.session_id]
    by_id = [a for a in pool if a.session_id.lower().startswith(spec_l)]
    if len(by_id) == 1:
        return by_id[0], ""
    k = kind_of(spec_l)
    cands = [a for a in pool if a.agent == k]
    if me and me.cwd:
        same = [a for a in cands if os.path.realpath(a.cwd or "") == os.path.realpath(me.cwd)]
        cands = same or cands
    if not cands:
        cands = [a for a in pool if (a.project_name or "").lower() == spec_l]
    if len(cands) == 1:
        return cands[0], ""
    if not cands:
        return None, f"no running agent matches '{spec}' (try `canopy who`)"
    names = ", ".join(f"{a.agent}:{short(a)}@{a.project_name}" for a in cands)
    return None, f"'{spec}' is ambiguous: {names}. Use the id, e.g. `canopy send {short(cands[0])} ...`"


def _recent(sender: str, target: str, window: float = 600.0) -> int:
    n, now = 0, time.time()
    try:
        for ln in MESSAGES_PATH.read_text().splitlines()[-500:]:
            r = json.loads(ln)
            if r.get("from_id") == sender and r.get("to_id") == target and now - r.get("ts", 0) < window:
                n += 1
    except (OSError, ValueError):
        pass
    return n


def log_message(rec: dict) -> None:
    try:
        MESSAGES_PATH.parent.mkdir(parents=True, exist_ok=True)
        with MESSAGES_PATH.open("a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def send(spec: str, text: str, as_kind: str | None = None) -> tuple[bool, str]:
    from canopy.deliver import type_into_tmux

    agents = live_agents()
    me = identify_self(agents, as_kind)
    target, err = find_target(agents, spec, me)
    if target is None:
        return False, err
    if target.status in (AgentStatus.WAITING_PERMISSION, AgentStatus.WAITING_ANSWER):
        return False, (f"{target.agent}:{short(target)} is waiting on the human "
                       "(permission/question); typing now would answer that prompt. Try again later.")
    me_id = me.session_id if me else ""
    if _recent(me_id, target.session_id) >= RATE_LIMIT:
        return False, f"rate limit: {RATE_LIMIT} messages in 10 min to this agent. Stop and let it work."
    text = " ".join(text.split())
    if not text:
        return False, "empty message"
    who = f"{me.agent}:{short(me)}@{me.project_name}" if me else "another agent"
    reply = f' (reply: canopy send {short(me)} "...")' if me else ""
    line = f"[canopy msg from {who}]{reply} {text}"
    if not type_into_tmux(target, line, True):
        return False, (f"couldn't reach {target.agent}:{short(target)}: it isn't in a tmux pane Canopy can see. "
                       "Start it from Canopy (T) or inside tmux.")
    log_message({"ts": time.time(), "from": me.agent if me else "?", "from_id": me_id,
                 "from_name": me.project_name if me else "", "to": target.agent, "to_id": target.session_id,
                 "to_name": target.project_name, "text": text})
    return True, f"sent to {target.agent}:{short(target)}@{target.project_name}"


def who_lines() -> list[str]:
    agents = live_agents()
    me = identify_self(agents)
    out = []
    for a in sorted(agents, key=lambda a: (a.cwd or "", a.agent)):
        mark = "  <- you" if me and a.session_id == me.session_id else ""
        out.append(f"{a.agent:<11} {short(a)}  {a.status.value:<18} {a.project_name}  {a.cwd}{mark}")
    return out or ["(no agents running)"]


GLOBAL_FILES = (
    Path.home() / ".claude" / "CLAUDE.md",                 # Claude Code, every project
    Path.home() / ".copilot" / "copilot-instructions.md",  # Copilot CLI, every project
    Path.home() / ".gemini" / "GEMINI.md",                 # Antigravity, every project
)


def init_global() -> list[str]:
    """Put the instructions in each agent's user-level file so they apply everywhere."""
    return init_dir(files=GLOBAL_FILES)


def init_dir(directory: str = ".", files=None) -> list[str]:
    """Add the collaboration instructions to CLAUDE.md, AGENTS.md and GEMINI.md in *directory*."""
    done = []
    paths = files or [Path(directory) / n for n in ("CLAUDE.md", "AGENTS.md", "GEMINI.md")]
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        cur = p.read_text() if p.exists() else ""
        if BLOCK_START in cur:
            i, j = cur.index(BLOCK_START), cur.index(BLOCK_END) + len(BLOCK_END)
            new = cur[:i] + INSTRUCTIONS.strip() + cur[j:]
        else:
            new = cur + ("\n\n" if cur.strip() else "") + INSTRUCTIONS
        if new != cur:
            p.write_text(new)
        done.append(str(p))
    return done
