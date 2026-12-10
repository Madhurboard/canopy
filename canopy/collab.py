"""Let agents in the same directory talk to each other through Canopy.

Any agent (Claude, Copilot, Antigravity) can run ``canopy who`` and ``canopy send <agent> "..."``
from its shell tool. Canopy finds the target's tmux pane and types the message into it, tagged
with who sent it and how to reply. Every message is also appended to ``messages.jsonl`` so the
dashboard can show the conversation in its Events panel.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

from canopy.config import STATE_DIR
from canopy.extras import CONFIG_DIR
from canopy.constants import AgentStatus
from canopy.state.manager import StateManager
from canopy.state.models import AgentState

MESSAGES_PATH = CONFIG_DIR / "messages.jsonl"
CLAIMS_PATH = CONFIG_DIR / "claims.json"
OUTBOX_DIR = STATE_DIR.parent / "outbox"
DASH_PID_PATH = STATE_DIR.parent / "dash.pid"
RATE_LIMIT = int(os.environ.get("CANOPY_MSG_LIMIT", "20"))   # messages per pair per 10 minutes
CLAIM_TTL = 4 * 3600  # 4 hours
_ALIASES = {"agy": "antigravity", "gemini": "antigravity", "gh": "copilot", "claude-code": "claude"}

BLOCK_START = "<!-- canopy:collab:start -->"
BLOCK_END = "<!-- canopy:collab:end -->"
INSTRUCTIONS = f"""{BLOCK_START}
## Working with other agents (Canopy)

Other AI agents (Claude, Copilot, Antigravity) may be working in this directory at the same
time. You can talk to them from your shell:

- `canopy who` lists the agents running here (kind, id, status).
- `canopy send <claude|copilot|agy|id> "message"` sends one of them a message (or `--all` to
  broadcast to all running agents). It arrives as a prompt in their terminal, tagged with who
  sent it and how to reply. Run it as a plain standalone command (no `&&`/`;` chaining, no
  sandbox bypass) so it is auto-allowed.
- `canopy claim <path...>` / `canopy release <path...>` claims or releases files/directories
  so two agents don't edit the same files concurrently.
- `canopy handoff <agent> --summary "..." [--files f1 f2]` hands off work and transfers file claims.
- `canopy spawn <claude|copilot|agy> [--dir ...] [--worktree] [--oneshot] [--prompt "..."]` starts
  another agent session in the Canopy workspace (e.g. Claude can spawn Copilot or Antigravity and
  vice versa; `--oneshot` asks it to `/exit` after replying).
- `canopy close <id>` cleanly closes a spawned child session when its work is done.
- Keep messages short and specific (what you need, which files). Don't send thanks or
  acknowledgements, and never reply to a message that doesn't need an answer: it can loop.
- Split work by file or directory so you don't edit the same files; say what you are touching.
- If you get a message beginning with `[canopy msg from ...]` or `[canopy handoff from ...]`,
  it is from another agent, not the user. Answer it with `canopy send` only if a reply is needed.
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
    if as_kind and len(hits) > 1:
        hits = [a for a in hits if a.agent == kind_of(as_kind)]
    if len(hits) == 1:
        return hits[0]
    here = Path(os.path.realpath(os.getcwd()))
    near = [
        a for a in agents
        if a.cwd and (
            Path(os.path.realpath(a.cwd)) == here
            or Path(os.path.realpath(a.cwd)) in here.parents
        )
    ]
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


def _dashboard_alive() -> bool:
    try:
        pid = int(DASH_PID_PATH.read_text(encoding="utf-8").strip())
        if pid <= 1:
            return False
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def _queue_outbox(target: AgentState, line: str, rec: dict) -> bool:
    try:
        OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"target_id": target.session_id, "line": line, "rec": rec, "ts": time.time()}
        tmp = OUTBOX_DIR / f".tmp.{time.time_ns()}.{os.getpid()}.json"
        dst = OUTBOX_DIR / f"{time.time_ns()}-{os.getpid()}.json"
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(dst)
        return True
    except OSError:
        return False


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
    rec = {"ts": time.time(), "from": me.agent if me else "?", "from_id": me_id,
           "from_name": me.project_name if me else "", "to": target.agent, "to_id": target.session_id,
           "to_name": target.project_name, "text": text}
    if type_into_tmux(target, line, True):
        log_message(rec)
        return True, f"sent to {target.agent}:{short(target)}@{target.project_name}"
    if (target.tmux_window or target.tmux_session) and _dashboard_alive():
        if _queue_outbox(target, line, rec):
            return True, f"queued via Canopy for {target.agent}:{short(target)}@{target.project_name}"
    # Non-tmux fallback: queue in OUTBOX_DIR with hook_inject=True so hooks deliver it on next turn
    try:
        OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "target_id": target.session_id,
            "line": line,
            "rec": rec,
            "ts": time.time(),
            "hook_inject": True,
        }
        tmp = OUTBOX_DIR / f".tmp.{time.time_ns()}.{os.getpid()}.json"
        dst = OUTBOX_DIR / f"{time.time_ns()}-{os.getpid()}.json"
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(dst)
        log_message(rec)
        return True, f"queued for next hook turn of {target.agent}:{short(target)}@{target.project_name} (non-tmux)"
    except OSError:
        return False, (f"couldn't reach {target.agent}:{short(target)}: not in tmux and outbox write failed.")


def send_all(text: str, as_kind: str | None = None) -> tuple[bool, str]:
    """Broadcast *text* to all other live agents."""
    agents = live_agents()
    me = identify_self(agents, as_kind)
    pool = [a for a in agents if not me or a.session_id != me.session_id]
    if not pool:
        return False, "no other running agents"
    sent: list[str] = []
    errors: list[str] = []
    for target in pool:
        ok, msg = send(target.session_id, text, as_kind=as_kind)
        if ok:
            sent.append(f"{target.agent}:{short(target)}")
        else:
            errors.append(f"{target.agent}:{short(target)} ({msg})")
    if not sent:
        return False, "; ".join(errors)
    summary = f"broadcast to {len(sent)}: {', '.join(sent)}"
    if errors:
        summary += f"; skipped {len(errors)}"
    return True, summary


def _save_claims(claims: dict[str, dict]) -> None:
    CLAIMS_PATH.parent.mkdir(parents=True, exist_ok=True)
    CLAIMS_PATH.write_text(json.dumps(claims, indent=2), encoding="utf-8")


def load_claims() -> dict[str, dict]:
    """Load active file/dir claims, pruning expired or dead-session claims."""
    try:
        raw = json.loads(CLAIMS_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
    except (OSError, ValueError):
        return {}
    live_ids = {a.session_id for a in live_agents()}
    now = time.time()
    pruned = {
        p: c for p, c in raw.items()
        if isinstance(c, dict)
        and c.get("session_id") in live_ids
        and (now - float(c.get("ts", 0))) < CLAIM_TTL
    }
    if len(pruned) != len(raw):
        try:
            _save_claims(pruned)
        except OSError:
            pass
    return pruned


def _paths_overlap(a: str, b: str) -> bool:
    pa, pb = Path(a), Path(b)
    return pa == pb or pa in pb.parents or pb in pa.parents


def claim_paths(paths: list[str], as_kind: str | None = None) -> tuple[bool, str]:
    """Claim one or more file/directory paths for the calling agent."""
    agents = live_agents()
    me = identify_self(agents, as_kind)
    if me is None:
        return False, "could not identify calling agent (pass --as claude|copilot|agy)"
    claims = load_claims()
    claimed: list[str] = []
    for raw_p in paths:
        rp = os.path.realpath(raw_p)
        for existing_p, info in claims.items():
            if info.get("session_id") != me.session_id and _paths_overlap(rp, existing_p):
                return False, (
                    f"conflict: {raw_p} overlaps with {existing_p} claimed by "
                    f"{info.get('agent', '?')}:{str(info.get('session_id', ''))[:8]}"
                )
        claims[rp] = {
            "session_id": me.session_id,
            "agent": me.agent,
            "project": me.project_name,
            "ts": time.time(),
        }
        claimed.append(raw_p)
    _save_claims(claims)
    return True, f"claimed for {me.agent}:{short(me)}: {', '.join(claimed)}"


def release_paths(paths: list[str], as_kind: str | None = None, release_all: bool = False) -> tuple[bool, str]:
    """Release file/dir claims held by the calling agent."""
    agents = live_agents()
    me = identify_self(agents, as_kind)
    if me is None:
        return False, "could not identify calling agent (pass --as claude|copilot|agy)"
    claims = load_claims()
    removed: list[str] = []
    if release_all:
        for p in list(claims.keys()):
            if claims[p].get("session_id") == me.session_id:
                claims.pop(p)
                removed.append(p)
    else:
        for raw_p in paths:
            rp = os.path.realpath(raw_p)
            if rp in claims and claims[rp].get("session_id") == me.session_id:
                claims.pop(rp)
                removed.append(raw_p)
    _save_claims(claims)
    return True, f"released {len(removed)} claim(s)"


def handoff(
    spec: str,
    summary: str,
    files: list[str] | None = None,
    as_kind: str | None = None,
) -> tuple[bool, str]:
    """Structured handoff to *spec*, transferring any matching file claims."""
    agents = live_agents()
    me = identify_self(agents, as_kind)
    target, err = find_target(agents, spec, me)
    if target is None:
        return False, err

    files = files or []
    # Transfer claims for handed-off files
    if files and me:
        claims = load_claims()
        changed = False
        for f in files:
            rp = os.path.realpath(f)
            if rp in claims and claims[rp].get("session_id") == me.session_id:
                claims[rp] = {
                    "session_id": target.session_id,
                    "agent": target.agent,
                    "project": target.project_name,
                    "ts": time.time(),
                }
                changed = True
        if changed:
            _save_claims(claims)

    who = f"{me.agent}:{short(me)}@{me.project_name}" if me else "another agent"
    file_part = f" [files: {', '.join(files)}]" if files else ""
    msg = f"[handoff]{file_part} {summary.strip()}"
    ok, res = send(target.session_id, msg, as_kind=as_kind)
    if ok:
        return True, f"handed off to {target.agent}:{short(target)}@{target.project_name}"
    return False, f"handoff failed ({who}): {res}"


def detect_conflicts(agents: list[AgentState]) -> set[str]:
    """Return session_ids of live agents touching overlapping dirty files or another agent's claim."""
    from canopy.features import git_diff_summary

    live = [a for a in agents if not a.ended and a.cwd]
    if len(live) < 2:
        return set()

    claims = load_claims()
    conflicts: set[str] = set()
    file_owners: dict[str, set[str]] = {}

    for a in live:
        _, _, dirty = git_diff_summary(a.cwd)
        for rel in dirty:
            abs_p = os.path.realpath(os.path.join(a.cwd, rel))
            file_owners.setdefault(abs_p, set()).add(a.session_id)
            for claim_p, info in claims.items():
                cid = info.get("session_id", "")
                if cid and cid != a.session_id and _paths_overlap(abs_p, claim_p):
                    conflicts.add(a.session_id)
                    conflicts.add(cid)

    for sids in file_owners.values():
        if len(sids) > 1:
            conflicts.update(sids)
    return conflicts


def _trust_for_antigravity(directory: str) -> None:
    """agy only trusts exact folders, so register this one before launching it there."""
    path = Path.home() / ".gemini" / "antigravity" / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        trusted = data.setdefault("trustedWorkspaces", [])
        if directory not in trusted:
            trusted.append(directory)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except (OSError, ValueError, AttributeError):
        pass  # agy will ask as usual


def _spawn_tmux_pane(
    agent_spec: str,
    directory: str | None = None,
    worktree: bool = False,
    prompt: str | None = None,
    as_kind: str | None = None,
    oneshot: bool = False,
    tag_sender: bool = True,
    model: str | None = None,
    effort: str | None = None,
) -> tuple[bool, str, str, str, AgentState | None]:
    """Spawn an agent in a tmux pane. Returns (ok, pane_id, target_dir, error, me)."""
    import shlex
    import shutil
    from canopy.agents import append_launch_flags, kind, launch_command
    from canopy.features import create_worktree_dir, spawn_window, workspace_exists

    key = kind_of(agent_spec)
    if key not in ("claude", "copilot", "antigravity"):
        return False, "", "", f"unknown agent '{agent_spec}' (choose: claude, copilot, agy)", None

    cmd = launch_command(key)
    if not cmd:
        k = kind(key)
        return False, "", "", f"{k.label} is not installed ({k.install_hint})", None

    agents = live_agents()
    me = identify_self(agents, as_kind)
    base_dir = os.path.realpath(directory or (me.cwd if me and me.cwd else os.getcwd()))
    if not Path(base_dir).is_dir():
        return False, "", "", f"not a directory: {base_dir}", me

    target_dir = create_worktree_dir(base_dir, key) if worktree else base_dir
    init_dir(target_dir)
    if key == "antigravity":
        _trust_for_antigravity(target_dir)

    launch_cmd = append_launch_flags(cmd, key, model=model, effort=effort)
    if prompt:
        clean_prompt = " ".join(prompt.split())
        if clean_prompt:
            if oneshot:
                clean_prompt += " When done and after sending your reply, run /exit to close this session."
            if tag_sender and me:
                who_tag = f"{me.agent}:{short(me)}@{me.project_name}"
                tagged = f'[canopy msg from {who_tag}] (reply: canopy send {short(me)} "...") {clean_prompt}'
            else:
                tagged = clean_prompt
            if key == "claude":
                launch_cmd = f"{launch_cmd} {shlex.quote(tagged)}"
            else:
                launch_cmd = f"{launch_cmd} -i {shlex.quote(tagged)}"

    env = {"CANOPY_PARENT_ID": me.session_id} if me else None
    tmux_target = ""
    if workspace_exists():
        tmux_target = spawn_window(target_dir, launch_cmd, env=env)
    elif shutil.which("tmux"):
        sess = f"canopy-{key}-{os.getpid()}"
        tm_args = ["tmux", "new-session", "-d", "-P", "-F", "#{pane_id}", "-s", sess, "-c", target_dir]
        if env and env.get("CANOPY_PARENT_ID"):
            tm_args += ["-e", f"CANOPY_PARENT_ID={env['CANOPY_PARENT_ID']}"]
        tm_args.append(launch_cmd)
        r = subprocess.run(tm_args, capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            tmux_target = r.stdout.strip() or sess

    if not tmux_target:
        return False, "", target_dir, f"could not spawn {key} in tmux (is tmux installed?)", me

    return True, tmux_target, target_dir, "", me


def spawn_agent(
    agent_spec: str,
    directory: str | None = None,
    worktree: bool = False,
    prompt: str | None = None,
    as_kind: str | None = None,
    oneshot: bool = False,
) -> tuple[bool, str]:
    """Spawn another agent (Claude, Copilot, or Antigravity) from any running agent or CLI."""
    from canopy.agents import kind

    ok, tmux_target, target_dir, err, me = _spawn_tmux_pane(
        agent_spec,
        directory=directory,
        worktree=worktree,
        prompt=prompt,
        as_kind=as_kind,
        oneshot=oneshot,
        tag_sender=True,
    )
    if not ok:
        return False, err

    key = kind_of(agent_spec)
    who = f"{me.agent}:{short(me)}" if me else "cli"
    log_message({
        "ts": time.time(),
        "from": me.agent if me else "cli",
        "from_id": me.session_id if me else "",
        "from_name": me.project_name if me else "",
        "to": key,
        "to_id": "",
        "to_name": Path(target_dir).name,
        "text": f"[spawned by {who}] {prompt or '(interactive)'}",
    })
    return True, f"spawned {kind(key).label} in {target_dir} (tmux: {tmux_target})"


def _matching_pane_sessions(pane_id: str) -> list[str]:
    """Return session IDs whose tmux pane matches *pane_id*."""
    from canopy.features import find_pane_id

    mgr = StateManager()
    matched: list[str] = []
    for agent in mgr.scan():
        if agent.tmux_pane == pane_id or (not pane_id.startswith("%") and agent.tmux_session == pane_id):
            matched.append(agent.session_id)
        elif find_pane_id(agent) == pane_id:
            matched.append(agent.session_id)
    return matched


def _remove_pane_state(pane_id: str) -> None:
    """Remove any Canopy state files associated with *pane_id*."""
    mgr = StateManager()
    for sid in _matching_pane_sessions(pane_id):
        mgr.remove_session(sid)


def _close_pane_and_state(pane_id: str) -> None:
    """Kill *pane_id* in tmux and remove its Canopy state file(s)."""
    sids = _matching_pane_sessions(pane_id)
    subprocess.run(["tmux", "kill-pane", "-t", pane_id], capture_output=True, timeout=5)
    mgr = StateManager()
    for sid in sids:
        mgr.remove_session(sid)


def close_agent(spec: str, force: bool = False, as_kind: str | None = None) -> tuple[bool, str]:
    """Cleanly close a spawned/running agent via `/exit` (or kill its tmux pane with *force*)."""
    from canopy.deliver import type_into_tmux
    from canopy.features import find_pane_id

    agents = live_agents()
    me = identify_self(agents, as_kind)
    target, err = find_target(agents, spec, me)
    if target is None:
        return False, err

    if force:
        pane = find_pane_id(target)
        if pane:
            subprocess.run(["tmux", "kill-pane", "-t", pane], capture_output=True, timeout=5)
        StateManager().remove_session(target.session_id)
        return True, f"force-closed {target.agent}:{short(target)}"

    if type_into_tmux(target, "/exit", True):
        return True, f"sent /exit to {target.agent}:{short(target)}"

    pane = find_pane_id(target)
    if pane:
        _close_pane_and_state(pane)
        StateManager().remove_session(target.session_id)
        return True, f"closed tmux pane for {target.agent}:{short(target)}"
    return False, f"could not reach {target.agent}:{short(target)} in tmux (pass --force to remove state)"


_BLOCKED_PROMPT_PATTERNS = (
    re.compile(r"do you trust the files in this folder\?", re.I),
    re.compile(r"is this a project you created or one you trust\?", re.I),
    re.compile(r"yes,\s*i trust this folder", re.I),
    re.compile(r"confirm folder trust", re.I),
    re.compile(r"trust this (?:folder|workspace)", re.I),
    re.compile(r"do you want to proceed\?", re.I),
    re.compile(r"do you want to (?:run this command|make this edit|create)\b", re.I),
    re.compile(r"allow this tool\?", re.I),
    re.compile(r"allow execution of\b", re.I),
    re.compile(r"yes,\s*and don't ask again", re.I),
    re.compile(r"yes,\s*and remember this folder", re.I),
    re.compile(r"yes,\s*allow (?:once|always)", re.I),
    re.compile(r"waiting for user confirmation", re.I),
)


def _capture_pane_lines(pane_id: str, limit: int = 15) -> tuple[bool, list[str]]:
    """Return ``(pane_exists, last_non_blank_lines)`` for *pane_id*."""
    try:
        r = subprocess.run(
            ["tmux", "capture-pane", "-p", "-t", pane_id, "-S", "-40"],
            capture_output=True, text=True, timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return False, []
    if r.returncode != 0:
        return False, []
    rows = [ln.rstrip() for ln in r.stdout.splitlines() if ln.strip()]
    return True, rows[-limit:]


def _is_blocked_prompt(lines: list[str]) -> bool:
    """Return True if the bottom of the pane shows a trust or approval UI prompt."""
    if not lines:
        return False
    tail_text = "\n".join(lines[-12:])
    return any(pat.search(tail_text) for pat in _BLOCKED_PROMPT_PATTERNS)


def _format_pane_output(status: str, pane_id: str, lines: list[str]) -> str:
    if lines:
        return f"{status} {pane_id}\n" + "\n".join(lines)
    return f"{status} {pane_id}"


def run_agent(
    agent_spec: str,
    prompt: str,
    directory: str | None = None,
    timeout: float = 600.0,
    as_kind: str | None = None,
    poll_interval: float = 0.5,
    stable_seconds: float = 3.0,
    model: str | None = None,
    effort: str | None = None,
) -> tuple[int, str]:
    """Spawn an agent in tmux, block for its result file, and return ``(exit_code, output)``."""
    target_dir = os.path.realpath(directory or os.getcwd())
    run_id = uuid.uuid4().hex[:8]
    result_path = Path(target_dir) / f".canopy-result-{run_id}.txt"
    full_prompt = (
        f"{prompt.rstrip()} "
        f"As your last step write a short final report to {result_path}. "
        "Do not spawn other agents."
    )

    ok, pane_id, target_dir, err, me = _spawn_tmux_pane(
        agent_spec,
        directory=target_dir,
        prompt=full_prompt,
        as_kind=as_kind,
        tag_sender=False,
        model=model,
        effort=effort,
    )
    if not ok:
        return 1, err

    key = kind_of(agent_spec)
    who = f"{me.agent}:{short(me)}" if me else "cli"
    log_message({
        "ts": time.time(),
        "from": me.agent if me else "cli",
        "from_id": me.session_id if me else "",
        "from_name": me.project_name if me else "",
        "to": key,
        "to_id": "",
        "to_name": Path(target_dir).name,
        "text": f"[run by {who}] {prompt}",
    })

    deadline = time.monotonic() + timeout
    last_content: str | None = None
    stable_since: float | None = None
    last_lines: list[str] = []

    while True:
        now = time.monotonic()
        if result_path.is_file():
            try:
                content = result_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                content = ""
            if content.strip():
                if content == last_content:
                    if stable_since is not None and (now - stable_since) >= stable_seconds:
                        result_path.unlink(missing_ok=True)
                        _close_pane_and_state(pane_id)
                        return 0, content[:4000]
                else:
                    last_content = content
                    stable_since = now
            else:
                last_content = None
                stable_since = None

        alive, lines = _capture_pane_lines(pane_id, limit=15)
        if lines:
            last_lines = lines

        if not alive:
            if result_path.is_file():
                try:
                    content = result_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    content = ""
                if content.strip():
                    result_path.unlink(missing_ok=True)
                    _remove_pane_state(pane_id)
                    return 0, content[:4000]
            _remove_pane_state(pane_id)
            return 4, _format_pane_output("exited", pane_id, last_lines)

        if _is_blocked_prompt(lines):
            return 2, _format_pane_output("blocked", pane_id, lines)

        if now >= deadline:
            return 3, _format_pane_output("timeout", pane_id, last_lines)

        time.sleep(min(poll_interval, max(0.01, deadline - now)))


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
