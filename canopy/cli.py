"""CLI argument parser and command dispatch for canopy."""

from __future__ import annotations

import argparse
import sys


# ------------------------------------------------------------------
# Command handlers
# ------------------------------------------------------------------

def _cmd_dash(args: argparse.Namespace) -> None:
    """Launch the Textual TUI dashboard."""
    from canopy.hooks.installer import ensure_hooks_synced
    from canopy.tui.app import run_dashboard

    ensure_hooks_synced()

    import os
    import shlex
    import shutil
    import sys

    if (not os.environ.get("TMUX") and not os.environ.get("CANOPY_INNER")
            and not os.environ.get("CANOPY_NO_TMUX") and shutil.which("tmux")):
        from canopy.features import bootstrap_workspace
        exe = shutil.which("canopy") or shutil.which("canopy") or sys.argv[0]
        bootstrap_workspace(shlex.quote(exe))  # attaches and never returns
    run_dashboard()


def _cmd_stage(args: argparse.Namespace) -> None:
    from canopy import features as F

    if args.action == "dash":
        F.focus_dash()
    elif args.action == "stage":
        F.focus_stage()
    else:
        F.stage_cycle(1 if args.action == "next" else -1)


def _cmd_status(args: argparse.Namespace) -> None:
    """Print a one-line status summary to stdout."""
    from canopy.state.manager import StateManager
    from canopy.state.models import StatusSummary

    manager = StateManager()
    agents = manager.scan()
    summary = StatusSummary.from_agents(agents)

    try:
        from rich.console import Console

        console = Console(highlight=False)
        line = summary.status_line()
        total = summary.total
        console.print(f"{line}  | total:{total}")
    except ImportError:
        line = summary.status_line()
        print(f"{line}  | total:{summary.total}")


def _cmd_list(args: argparse.Namespace) -> None:
    """List agents with status in a compact table."""
    from canopy.constants import STATUS_DISPLAY
    from canopy.state.manager import StateManager

    manager = StateManager()
    agents = manager.scan()

    if not agents:
        print("No active agents.")
        return

    try:
        from rich.console import Console
        from rich.table import Table

        console = Console(highlight=False)
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column("#", justify="right", style="dim", width=3)
        table.add_column("PROJECT", min_width=12)
        table.add_column("SESSION", min_width=16, style="dim italic")
        table.add_column("STATUS", min_width=12)
        table.add_column("TOOL", min_width=6)
        table.add_column("UPTIME", justify="right", min_width=8)

        for idx, agent in enumerate(agents, start=1):
            symbol, label, color = STATUS_DISPLAY.get(
                agent.status,
                ("?", "???", "#888888"),
            )
            status_str = f"[{color}]{symbol} {label}[/{color}]"
            tool_str = agent.last_tool or "-"
            session = (agent.session_name or "")[:40]
            table.add_row(
                str(idx),
                agent.project_name or agent.session_id[:12],
                session,
                status_str,
                tool_str,
                agent.uptime,
            )

        console.print(table)

    except ImportError:
        header = (
            f" {'#':>3}  {'PROJECT':<14} {'SESSION':<18}"
            f" {'STATUS':<12} {'TOOL':<8} {'UPTIME':>8}"
        )
        print(header)
        for idx, agent in enumerate(agents, start=1):
            symbol, label, _color = STATUS_DISPLAY.get(
                agent.status,
                ("?", "???", "#888888"),
            )
            status_str = f"{symbol} {label}"
            tool_str = agent.last_tool or "-"
            name = agent.project_name or agent.session_id[:12]
            session = (agent.session_name or "")[:18]
            print(
                f" {idx:>3}  {name:<14} {session:<18}"
                f" {status_str:<12} {tool_str:<8} {agent.uptime:>8}"
            )


_ALL_AGENTS = ("claude", "copilot", "antigravity")


def _agents_from_args(args: argparse.Namespace) -> tuple[str, ...]:
    """--agent may repeat; default is Claude only (unchanged behaviour)."""
    chosen = getattr(args, "agent", None) or ["claude"]
    if "all" in chosen:
        return _ALL_AGENTS
    return tuple(dict.fromkeys(chosen))


def _cmd_init(args: argparse.Namespace) -> None:
    """Install Canopy hooks into Claude Code settings."""
    from canopy.hooks.installer import install_extra_hooks, install_hooks

    agents = _agents_from_args(args)
    if "claude" in agents:
        install_hooks(dry_run=args.dry_run)
    extra = tuple(a for a in agents if a != "claude")
    if extra:
        install_extra_hooks(extra, dry_run=args.dry_run)


def _cmd_uninstall(args: argparse.Namespace) -> None:
    """Remove Canopy hooks from settings."""
    from canopy.hooks.installer import uninstall_extra_hooks, uninstall_hooks

    agents = _agents_from_args(args)
    if "claude" in agents:
        uninstall_hooks()
    extra = tuple(a for a in agents if a != "claude")
    if extra:
        uninstall_extra_hooks(extra)


def _cmd_tmux_widget(args: argparse.Namespace) -> None:
    """Output tmux status-right formatted string."""
    from canopy.tmux.statusbar import render_status_widget

    print(render_status_widget())


def _cmd_doctor(args: argparse.Namespace) -> None:
    """Check dependencies, hooks, and environment setup."""
    from canopy.doctor import run_doctor

    raise SystemExit(run_doctor())


def _cmd_limits_setup(args: argparse.Namespace) -> None:
    """Wrap Claude Code's statusLine so plan rate limits reach the dashboard."""
    import json
    import shutil
    import sys
    from pathlib import Path

    settings_path = Path.home() / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text())
    sl = settings.get("statusLine") or {}
    current = sl.get("command", "") or ""
    tap = f"{sys.executable} -m canopy.limits"
    if tap in current:
        print("Already set up.")
        return
    new = f"{tap} -- sh -c {json.dumps(current)}" if current else tap
    if args.dry_run:
        print(f"statusLine.command would become:\n  {new}")
        return
    shutil.copy(settings_path, settings_path.with_suffix(".json.bak-canopy-limits"))
    settings["statusLine"] = {**sl, "type": "command", "command": new}
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")
    print(f"Done. Backup: {settings_path}.bak-canopy-limits")
    print("Limits appear after your next Claude Code message (new sessions pick it up).")


# ------------------------------------------------------------------
# Main entry point
# ------------------------------------------------------------------

def _cmd_who(args: argparse.Namespace) -> None:
    from canopy.collab import who_lines

    print("\n".join(who_lines()))


def _cmd_send(args: argparse.Namespace) -> None:
    from canopy.collab import send, send_all

    if args.all:
        parts = ([args.to] if args.to else []) + list(args.message)
        ok, msg = send_all(" ".join(parts), args.as_kind)
    else:
        if not args.to or not args.message:
            print("usage: canopy send <to> <message...>", file=sys.stderr)
            sys.exit(1)
        ok, msg = send(args.to, " ".join(args.message), args.as_kind)
    print(msg, file=sys.stdout if ok else sys.stderr)
    if not ok:
        sys.exit(1)


def _cmd_claim(args: argparse.Namespace) -> None:
    from canopy.collab import claim_paths, load_claims

    if not args.paths:
        claims = load_claims()
        if not claims:
            print("(no active claims)")
            return
        for p, info in claims.items():
            print(f"{info.get('agent', '?')}:{str(info.get('session_id', ''))[:8]}  {p}")
        return
    ok, msg = claim_paths(args.paths, args.as_kind)
    print(msg, file=sys.stdout if ok else sys.stderr)
    if not ok:
        sys.exit(1)


def _cmd_release(args: argparse.Namespace) -> None:
    from canopy.collab import release_paths

    ok, msg = release_paths(args.paths, args.as_kind, release_all=args.all)
    print(msg, file=sys.stdout if ok else sys.stderr)
    if not ok:
        sys.exit(1)


def _cmd_handoff(args: argparse.Namespace) -> None:
    from canopy.collab import handoff

    ok, msg = handoff(args.to, args.summary, args.files, args.as_kind)
    print(msg, file=sys.stdout if ok else sys.stderr)
    if not ok:
        sys.exit(1)


def _cmd_spawn(args: argparse.Namespace) -> None:
    from canopy.collab import spawn_agent

    ok, msg = spawn_agent(
        args.agent,
        directory=args.dir,
        worktree=args.worktree,
        prompt=args.prompt,
        as_kind=args.as_kind,
        oneshot=args.oneshot,
    )
    print(msg, file=sys.stdout if ok else sys.stderr)
    if not ok:
        sys.exit(1)


def _cmd_close(args: argparse.Namespace) -> None:
    from canopy.collab import close_agent

    ok, msg = close_agent(args.target, force=args.force, as_kind=args.as_kind)
    print(msg, file=sys.stdout if ok else sys.stderr)
    if not ok:
        sys.exit(1)


def _cmd_run(args: argparse.Namespace) -> None:
    from pathlib import Path
    from canopy.collab import run_agent

    if args.prompt_file:
        try:
            prompt = Path(args.prompt_file).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"cannot read prompt file {args.prompt_file}: {exc}", file=sys.stderr)
            sys.exit(1)
    else:
        prompt = args.prompt or ""

    code, out = run_agent(
        args.agent,
        prompt,
        directory=args.dir,
        timeout=args.timeout,
        model=args.model,
        effort=args.effort,
    )
    print(out, file=sys.stderr if code == 1 else sys.stdout)
    if code != 0:
        sys.exit(code)


def _cmd_models(args: argparse.Namespace) -> None:
    import subprocess
    from canopy.agents import agy_path, kind
    from canopy.collab import kind_of

    key = kind_of(args.agent)
    if key == "antigravity":
        agy = agy_path()
        if not agy:
            k = kind(key)
            print(f"{k.label} is not installed ({k.install_hint})", file=sys.stderr)
            sys.exit(1)
        try:
            r = subprocess.run([agy, "models"], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"failed to run {agy} models: {exc}", file=sys.stderr)
            sys.exit(1)
        if r.stdout:
            print(r.stdout, end="" if r.stdout.endswith("\n") else "\n")
        if r.stderr:
            print(r.stderr, end="" if r.stderr.endswith("\n") else "\n", file=sys.stderr)
        if r.returncode != 0:
            sys.exit(r.returncode)
    elif key == "copilot":
        print("copilot --model <name> accepts model names (for example: claude-sonnet-4, gpt-5).")
        print("Run `copilot help` for details.")
    elif key == "claude":
        print("claude --model <name> accepts model aliases (sonnet, opus, haiku) or full model IDs.")
        print("Run `claude --help` for details.")
    else:
        print(f"unknown agent '{args.agent}' (choose: claude, copilot, agy)", file=sys.stderr)
        sys.exit(1)


def _cmd_collab(args: argparse.Namespace) -> None:
    from canopy.collab import init_dir, init_global

    paths = init_global() if args.global_ else init_dir(args.directory)
    for path in paths:
        print(f"Updated: {path}")
    print("Agents started from now on will know about `canopy who` / `canopy send`.")


def _cmd_preset(args: argparse.Namespace) -> None:
    from canopy.features import load_presets, spawn_preset

    presets = load_presets()
    if not args.name:
        for name, members in presets.items():
            desc = ", ".join(m.get("agent", "claude") + (" [wt]" if m.get("worktree") else "") for m in members)
            print(f"{name:12s} {desc}")
        return
    ok, msg = spawn_preset(args.name, args.dir)
    print(msg)
    if not ok:
        sys.exit(1)


def _cmd_copilot_token(args: argparse.Namespace) -> None:
    import getpass
    import os

    from canopy.quota import COPILOT_TOKEN_FILE, fetch_copilot

    token = getpass.getpass("GitHub token (input hidden): ").strip()
    if not token:
        print("No token entered; nothing saved.")
        return
    COPILOT_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(COPILOT_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    res = fetch_copilot() or {}
    print(f"Saved to {COPILOT_TOKEN_FILE}. Check: " + (res.get("hint") or "OK, quota readable."))


def main() -> None:
    from canopy import __version__

    parser = argparse.ArgumentParser(
        prog="canopy",
        description="Orchestrator dashboard for multiple Claude Code sessions",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    # init
    p_init = subparsers.add_parser("init", help="Install hooks into Claude Code settings")
    p_init.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Print what would change without writing",
    )
    p_init.add_argument(
        "--agent", action="append", choices=[*_ALL_AGENTS, "all"],
        help="Which CLI to install hooks for (repeatable; default: claude)",
    )
    p_init.set_defaults(func=_cmd_init)

    # uninstall
    p_uninstall = subparsers.add_parser("uninstall", help="Remove hooks from settings")
    p_uninstall.add_argument(
        "--agent", action="append", choices=[*_ALL_AGENTS, "all"],
        help="Which CLI to remove hooks for (repeatable; default: claude)",
    )
    p_uninstall.set_defaults(func=_cmd_uninstall)

    # status (quick one-liner for scripts/tmux)
    p_status = subparsers.add_parser("status", help="Print one-line status summary")
    p_status.set_defaults(func=_cmd_status)

    # list (table for terminal)
    p_list = subparsers.add_parser("list", help="List agents with status table")
    p_list.set_defaults(func=_cmd_list)

    p_who = subparsers.add_parser("who", help="List running agents (for agents to find each other)")
    p_who.set_defaults(func=_cmd_who)

    p_send = subparsers.add_parser("send", help="Send a message to another running agent")
    p_send.add_argument("to", nargs="?", default="", help="claude | copilot | agy | session id prefix | project name")
    p_send.add_argument("message", nargs="*")
    p_send.add_argument("--all", action="store_true", help="Broadcast message to all other running agents")
    p_send.add_argument("--as", dest="as_kind", default=None,
                        help="Which agent you are (only needed when it can't be detected)")
    p_send.set_defaults(func=_cmd_send)

    p_claim = subparsers.add_parser("claim", help="Claim file/directory paths (or list active claims)")
    p_claim.add_argument("paths", nargs="*")
    p_claim.add_argument("--as", dest="as_kind", default=None)
    p_claim.set_defaults(func=_cmd_claim)

    p_release = subparsers.add_parser("release", help="Release claimed file/directory paths")
    p_release.add_argument("paths", nargs="*")
    p_release.add_argument("--all", action="store_true", help="Release all claims held by this agent")
    p_release.add_argument("--as", dest="as_kind", default=None)
    p_release.set_defaults(func=_cmd_release)

    p_handoff = subparsers.add_parser("handoff", help="Structured handoff to another agent with file claims")
    p_handoff.add_argument("to", help="claude | copilot | agy | session id prefix | project name")
    p_handoff.add_argument("--summary", required=True, help="Handoff summary")
    p_handoff.add_argument("--files", nargs="*", default=[], help="Files to hand off")
    p_handoff.add_argument("--as", dest="as_kind", default=None)
    p_handoff.set_defaults(func=_cmd_handoff)

    p_spawn = subparsers.add_parser("spawn", help="Spawn another agent (claude, copilot, agy) in tmux")
    p_spawn.add_argument("agent", help="claude | copilot | agy")
    p_spawn.add_argument("--dir", default=None, help="Target directory (default: caller's cwd)")
    p_spawn.add_argument("--worktree", action="store_true", help="Create an isolated git worktree")
    p_spawn.add_argument("--prompt", default=None, help="Initial prompt to send after boot")
    p_spawn.add_argument("--oneshot", action="store_true", help="Ask the spawned agent to /exit after replying")
    p_spawn.add_argument("--as", dest="as_kind", default=None)
    p_spawn.set_defaults(func=_cmd_spawn)

    p_close = subparsers.add_parser("close", help="Cleanly close a spawned child agent (/exit or --force)")
    p_close.add_argument("target", help="claude | copilot | agy | session id prefix | project name")
    p_close.add_argument("--force", action="store_true", help="Kill tmux pane and remove state file immediately")
    p_close.add_argument("--as", dest="as_kind", default=None)
    p_close.set_defaults(func=_cmd_close)

    p_run = subparsers.add_parser("run", help="Run an agent in tmux and wait for its result")
    p_run.add_argument("agent", help="claude | copilot | agy")
    p_run_prompt = p_run.add_mutually_exclusive_group(required=True)
    p_run_prompt.add_argument("--prompt", default=None, help="Task prompt for the agent")
    p_run_prompt.add_argument("--prompt-file", default=None, help="File containing the task prompt")
    p_run.add_argument("--dir", default=None, help="Target directory (default: cwd)")
    p_run.add_argument("--timeout", type=float, default=600.0, help="Timeout in seconds (default: 600)")
    p_run.add_argument("--model", default=None, help="Model name to pass to the agent")
    p_run.add_argument(
        "--effort",
        default=None,
        choices=("none", "minimal", "low", "medium", "high", "xhigh", "max"),
        help="Effort level to pass to the agent",
    )
    p_run.set_defaults(func=_cmd_run)

    p_models = subparsers.add_parser("models", help="Show available models for an agent")
    p_models.add_argument("agent", help="claude | copilot | agy")
    p_models.set_defaults(func=_cmd_models)

    p_collab = subparsers.add_parser(
        "collab", help="Tell agents in a directory how to message each other (CLAUDE.md/AGENTS.md/GEMINI.md)")
    p_collab.add_argument("directory", nargs="?", default=".")
    p_collab.add_argument("--global", dest="global_", action="store_true",
                          help="Install in each agent's user-level instructions (applies to every project)")
    p_collab.set_defaults(func=_cmd_collab)

    p_preset = subparsers.add_parser("preset", help="Spawn a multi-agent team preset (~/.config/canopy/presets.yaml)")
    p_preset.add_argument("name", nargs="?", default="", help="Preset name (omit to list available presets)")
    p_preset.add_argument("--dir", default=".", help="Project folder (default: current directory)")
    p_preset.set_defaults(func=_cmd_preset)

    # tmux-widget (for tmux status-right)
    p_widget = subparsers.add_parser(
        "tmux-widget",
        help="Output for tmux status-right (called by tmux)",
    )
    p_widget.set_defaults(func=_cmd_tmux_widget)

    p_limits = subparsers.add_parser(
        "limits-setup", help="Show plan rate limits (5h/weekly) in the dashboard",
    )
    p_limits.add_argument("--dry-run", action="store_true", default=False)
    p_limits.set_defaults(func=_cmd_limits_setup)

    p_cptoken = subparsers.add_parser(
        "copilot-token", help="Save a GitHub token so the dashboard can show Copilot quota",
    )
    p_cptoken.set_defaults(func=_cmd_copilot_token)

    p_stage = subparsers.add_parser("stage", help="Control the workspace stage (used by key bindings)")
    p_stage.add_argument("action", choices=["next", "prev", "dash", "stage"])
    p_stage.set_defaults(func=_cmd_stage)

    # doctor
    p_doctor = subparsers.add_parser("doctor", help="Check dependencies, hooks, and setup")
    p_doctor.set_defaults(func=_cmd_doctor)

    args = parser.parse_args()

    # Default: no subcommand → launch dashboard
    if args.command is None:
        _cmd_dash(args)
    else:
        args.func(args)
