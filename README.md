<p align="center"><img src="docs/banner.png" alt="Canopy: mission control for your AI coding agents" width="860"></p>

<p align="center">
  <a href="https://github.com/Madhurboard/canopy/actions/workflows/ci.yml"><img src="https://github.com/Madhurboard/canopy/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

**A forest-themed mission-control dashboard for all your AI coding agent sessions: [Claude Code](https://docs.claude.com/en/docs/claude-code), [GitHub Copilot CLI](https://docs.github.com/en/copilot/concepts/agents/copilot-cli) and Google Antigravity.**

Canopy is a terminal UI that shows every running session in one place: what each agent is doing, what it costs, how full its context is, how much plan quota is left, and what needs your attention. Built for people who run many agents at once.

<p align="center"><img src="docs/screenshot.png" alt="Canopy dashboard (demo data)" width="900"></p>

> Status: personal project, alpha quality. Works in **any terminal** on macOS (the tmux workspace is terminal-independent) and on Linux; Warp, iTerm2 and Terminal.app get a few extra conveniences, see [Which terminal?](#which-terminal).

## Quick install (macOS)

```bash
curl -fsSL https://raw.githubusercontent.com/Madhurboard/canopy/main/scripts/install.sh | bash
canopy
```

The script installs `tmux`, `jq`, `pipx` (and Python 3.10+ if needed) with Homebrew, installs Canopy, and sets up hooks for whichever of Claude Code, Copilot CLI and Antigravity it finds. Use `bash -s -- --agents all` to force all three, or `--dry-run` to preview. Prefer to do it by hand? See [Install](#install).

## What Canopy adds over canopy

| Area | What you get |
|---|---|
| **Look** | Transparent background (shows your terminal wallpaper), a forest colour theme, `▲ CANOPY` branding and a tab-title glyph. `CANOPY_THEME=nord` restores the original colours. |
| **Plan limits** | Header shows your Claude 5-hour and weekly usage bars with reset times and a "full in 2h10m / ok" burn-rate forecast. |
| **Cost** | Per-agent `COST` column, folder-level totals in the detail panel, a 7-day per-project history (`H`) and optional daily budgets with alerts (`U`). |
| **Context alerts** | `!` badge at 80% context, a toast and a macOS notification, and `C` sends `/compact`. |
| **Stuck / loop detector** | `STUCK` (working but silent for 5 min) and `LOOP?` (repeated errors) badges with notifications. |
| **Pings** | macOS notification when an agent *finishes* a long task or *needs you* (permission/answer). |
| **One-place workspace** | `canopy` opens a tmux workspace: the dashboard on the left and a **stage** on the right. Press `→` on any agent and it appears on the stage instantly (tmux `swap-pane`), with no tab or window juggling. |
| **Spawn** | `T` starts a new session and `B` a git worktree + session, as new windows of the workspace (auto-shown on the stage). Outside the workspace they fall back to new Warp tabs. |
| **Warp + VS Code agents** | Jump to Warp agents by tab, resume VS Code agents in a Warp tab, approve/deny and message agents in Warp (via keystrokes) or tmux (via `send-keys`). |
| **Message agents** | `M` types a prompt into the selected agent without switching to it. |
| **Live preview** | The detail panel shows the last lines of a tmux agent's terminal. |
| **Organise** | `E` nicknames agents, `G` groups by terminal or folder, `K` kills, `Z` restarts (resume in a new tab). |

Everything from upstream canopy is still here: real-time hook-driven tracking, approve/deny (`y`/`n`/`Y`), YOLO mode, rules engine, action queue, event log, tmux integration.

## Requirements

- macOS (best tested) or Linux; Python 3.10+
- `tmux`: powers the workspace, sending keys (approve, `/compact`, messages) and live preview
- `jq`: used by the hook scripts
- At least one agent: [Claude Code](https://docs.claude.com/en/docs/claude-code), [Copilot CLI](https://docs.github.com/en/copilot/concepts/agents/copilot-cli) (`npm install -g @github/copilot`) or [Antigravity](https://antigravity.google) (`agy`)
- Optional, macOS only: Accessibility access for your terminal if you want Canopy to type into Warp tabs (see below)

### Which terminal?

**Warp is not required.** Run `canopy` from any terminal: it creates a tmux workspace (dashboard on the left, the selected agent on the right) and everything in it works the same in Terminal.app, iTerm2, Ghostty, Warp, VS Code's terminal, and so on.

Terminal-specific bits only apply to agents that were started *outside* the workspace:

| Terminal | What works |
|---|---|
| Any (via the tmux workspace) | Dashboard, stage, spawn (`T`/`B`), approve/deny, messages, `/compact`, resume, quota, cost |
| iTerm2, Terminal.app | Jump to tabs; new sessions outside tmux open as new tabs |
| Warp | Same, plus tab lookup and typing into Warp tabs (needs Accessibility permission) |
| Ghostty / others | Workspace features only; jumping to existing tabs is limited |

## Install

### One command

```bash
curl -fsSL https://raw.githubusercontent.com/Madhurboard/canopy/main/scripts/install.sh | bash
```

### By hand (macOS)

```bash
brew install tmux jq pipx
pipx ensurepath
pipx install git+https://github.com/Madhurboard/canopy.git

canopy init --agent all          # or just: canopy init   (Claude Code only)
canopy                           # start the dashboard
```

Update later with `pipx upgrade canopy-tui` (or re-run the one-liner). Without pipx: `pip install --user git+https://github.com/Madhurboard/canopy.git`.

### 1. Install the hooks

Canopy learns about sessions through Claude Code hooks.

```bash
canopy init        # adds hooks to ~/.claude/settings.json (backs up first)
```

Restart any running Claude Code sessions so they pick the hooks up. `canopy uninstall` removes them.

#### GitHub Copilot CLI and Google Antigravity CLI

Canopy can also track [Copilot CLI](https://docs.github.com/en/copilot/concepts/agents/hooks) and Antigravity CLI sessions next to your Claude ones (tagged `[COPILOT]` / `[AGY]`):

```bash
canopy init --agent copilot --agent antigravity   # or: --agent all
canopy uninstall --agent copilot                  # removes only Canopy's hooks
```

- Copilot: writes `~/.copilot/hooks/canopy.json` (a file Canopy owns). Status, tools, permission prompts and notifications all work; sessions can be resumed into the workspace (the VS Code copy is left running).
- Antigravity: adds a `canopy` entry to `~/.gemini/config/hooks.json` (your other hooks are kept, with a backup). It has no permission/notification event, so you get WORK/IDLE/ERR but no `PERM`/`WAIT`. `→` resumes the conversation in the workspace with `agy --app_data_dir=antigravity --conversation <id>`; the app/IDE's own `agy --hub` process is left running (it serves every conversation), so the original panel stays open.
- **Quota per agent:** the header shows one line per agent. Claude's 5-hour/weekly limits as before; **AGY** shows your Antigravity 5-hour and weekly quota (from `agy usage`, no setup); **COPILOT** shows premium requests used this month, but only if you set `CANOPY_COPILOT_TOKEN` to a GitHub token, or run `canopy copilot-token` (saves one to `~/.config/canopy/copilot_token`) (persists across terminals; without it the line shows a hint, and `canopy doctor` reports the status) (Canopy never searches your keychain or other tools' files for one).
- **Compact:** `C` sends `/compact` to the selected agent (Claude, Copilot CLI or Antigravity) when it runs in tmux / the workspace; otherwise the command is copied to your clipboard.
- **Cost & context %:** Claude Code (from `~/.claude/projects/**/*.jsonl`) and Copilot CLI (from `~/.copilot/session-state/<id>/events.jsonl`, including exact `totalNanoAiu` cost and context %) both show `COST` and `CTX` in the dashboard. Antigravity cost/context % are not yet exposed by `agy`. Approve/deny keys (`y`/`n`) rely on tmux and are not verified for non-Claude agents.

### 2. (Optional) Show your plan limits

Claude Code passes rate-limit info to the status line. This wraps your existing status line so Canopy can read it too:

```bash
canopy limits-setup --dry-run   # preview
canopy limits-setup             # apply (backup: settings.json.bak-canopy-limits)
```

### 3. Run it

```bash
canopy          # launch dashboard + tmux stage
canopy doctor   # verify Python, jq, tmux, hooks, and plan limits
```

For a transparent background, set your terminal's background opacity/wallpaper; Canopy uses your terminal's default background.

## Keys

Press `?` in the app for the full list. The essentials:

| Key | Action |
|---|---|
| `j`/`k`, `1`-`0` | Move / select agent |
| `→` | Show agent on the stage (workspace) / jump to its tab |
| `y` / `n` / `Y` | Approve / deny / approve all permission requests |
| `!` | YOLO mode (auto-approve) |
| `T` | New session: pick Claude / Copilot / Antigravity (`c`/`p`/`a` or arrows + Enter), then the folder |
| `B` | New session on a fresh git worktree (same agent picker) |
| `P` | Spawn a multi-agent team preset (`~/.config/canopy/presets.yaml`, or built-in `duo`/`trio`/`pair`) |
| `/` | Filter agents by project, branch, status, tool, or kind (`Esc` clears) |
| `Q` | Question stack: every agent asking you something, answer inline (pops up on its own) |
| `M` | Message the selected agent |
| `L` | Collab threads & active file claims (`r` refreshes) |
| `C` | Send `/compact` |
| `E` | Nickname the agent (`-` clears) |
| `G` | Group by terminal / folder |
| `H` | Cost history |
| `U` | Daily budget for the folder (`-` clears) |
| `K` / `Z` | Kill / restart agent |
| `O` | Open the agent's folder in VS Code (focuses the existing window on macOS) |
| `d` | Toggle detail panel |
| `q` | Quit |

## Configuration

| Setting | Purpose |
|---|---|
| `CANOPY_THEME=nord` | Original colour theme instead of the forest one |
| `CANOPY_STUCK_SECS=300` | Seconds of silence before `STUCK` |
| `CANOPY_LOOP_ERRORS=3` | Errors within 3 min before `LOOP?` |
| `CANOPY_CTX_ALERT=80` | Context % that triggers the alert |
| `CANOPY_NO_TMUX=1` | Run the plain dashboard without opening the `canopy` tmux workspace (and don't wrap spawned sessions in tmux) |
| `~/.config/canopy/rules.yaml` | Auto-approve / deny rules (upstream feature) |
| `~/.config/canopy/presets.yaml` | Custom multi-agent team presets (`P` / `canopy preset`) |
| `~/.config/canopy/names.json`, `budgets.json`, `ledger.json`, `limits_history.json`, `claims.json` | Canopy's own state (nicknames, budgets, cost history, limit samples, file claims) |

## Sessions survive restarts

Canopy remembers every session it has seen in `~/.config/canopy/sessions.json` (14 days; `CANOPY_REMEMBER_DAYS` to change). After you quit Canopy, restart tmux or reboot, sessions that are no longer running show up at the bottom as dim `↻ END` rows. Press `→` on one to resume it in the workspace (`claude --resume`, `copilot --resume`, or `agy --conversation`), and `K` to forget it.

## The workspace (one place for all sessions)

Running `canopy` (outside tmux) creates and attaches a tmux session called `canopy`:

```
┌─────────────────────┬──────────────────────────────┐
│  Canopy dashboard   │  stage: the selected agent   │
│  (left)             │  (any session, live, typeable)│
└─────────────────────┴──────────────────────────────┘
  status bar: one tmux window per agent
```

- `→` swaps the selected agent's pane onto the stage in one tmux call (focus stays on the dashboard so you can keep pressing `→`/`j`/`k`). `Tab` moves focus to the stage.
- **Keys that work while you're typing in the stage** (tmux root bindings, active only in the workspace session): `Ctrl+Space` toggles dashboard ↔ stage (also `F2` / `Ctrl+\`), `F3`/`F4` previous/next agent, `F5` focus stage.
- `A` moves every non-tmux agent into the workspace in one go, so every later switch is instant.
- `→` swaps the selected agent's pane onto the stage. Click the right pane (mouse is on) to type to it.
- `T` / `B` / `Z` start sessions as new windows of this workspace. Pressing `→` on a Warp or VS Code session moves it in automatically (see Limitations).
- Quit the dashboard and run `canopy` again to get it back; agents keep running.
- Set `CANOPY_NO_TMUX=1` to run the plain dashboard, `CANOPY_SESSION=name` to rename the session.
- Panes are found by their terminal (tty), so everything keeps working after panes are swapped around.

## How agent control works

- **Workspace / tmux agents** are controlled with `tmux send-keys`: approvals, messages and `/compact` are sent silently. Sessions started with `T`/`B` run in their own tmux session (`cl-<folder>-<id>`), so they always support this.
- **Warp agents (not in tmux)** are found by cycling tabs (`⌘1`…`⌘9`) and matching the tab title to the session's title in `~/.claude/projects/**/*.jsonl`, then typed into with System Events keystrokes. This briefly takes over your keyboard and needs Accessibility permission.
- **VS Code agents** can't be driven directly, so Canopy resumes the same session (`claude --resume <id>`) in a new Warp tab.

## Agents working together

Claude, Copilot and Antigravity can share a directory, spawn each other, claim files, and message each other through Canopy:

```bash
canopy collab --global          # once: every agent remembers this in every project (~/.claude, ~/.copilot, ~/.gemini)
canopy collab .                 # or per project only (CLAUDE.md / AGENTS.md / GEMINI.md)
canopy who                      # an agent lists who else is running
canopy send copilot "please write tests for api/users.py"
canopy send --all "splitting work: claude owns api/"
canopy claim api/users.py       # claim file/directory (rejects overlaps with other agents)
canopy release api/users.py     # release a claim (or --all)
canopy handoff copilot --summary "take over api/" --files api/users.py
canopy spawn copilot --worktree --prompt "write tests" --oneshot
canopy run claude --prompt "summarize repo" --timeout 300  # block until result file (exit 0/2/3/4)
canopy close copilot            # cleanly close a spawned child (/exit, or --force)
canopy preset duo               # spawn a multi-agent team preset in one command
```

- **Collab thread view (`L`)**: Inspect full `from -> to` message threads and active file claims in the dashboard.
- **Child session tree**: Agents spawned via `canopy spawn` track `parent_id` and nest directly under their parent (`├─` / `└─`) in the Agents list.
- **Conflict detection (`CNFLT`)**: If two live agents modify the same file or touch another agent's claimed path, both rows show a `CNFLT` badge.
- **Delivery & safety**: Tmux agents receive messages immediately (`[canopy msg from ...]`); non-tmux agents receive queued outbox messages on their next hook turn. Canopy never types into an agent waiting on a permission prompt or question, and rate-limits each pair to 20 messages per 10 minutes (`CANOPY_MSG_LIMIT`).

## Limitations

- `→` on an agent that isn't in tmux (a Warp tab, a VS Code panel or terminal) **moves it into the workspace**: the original process is stopped and the same session is resumed in a tmux window and shown on the stage. If the agent is mid-task you are asked to confirm. Optional legacy behaviours: `CANOPY_VSCODE_JUMP=1` (focus the VS Code window and open the session there) and `CANOPY_TAB_JUMP=1` (heuristic Warp tab search).

- Warp has no public tab API: the tab lookup is heuristic and only searches the first 9 tabs.
- Plan-limit data only appears after the status-line wrapper has run once; the forecast needs a few samples.
- Cost history starts from when you first run Canopy.
- Changes to the status line or hooks edit `~/.claude/settings.json`; backups are made, but review the diffs if you have a custom setup.

## Development

```bash
git clone https://github.com/Madhurboard/canopy.git && cd canopy
python -m venv .venv && . .venv/bin/activate
pip install -e .
canopy
```

## Credits & license

Released under the [MIT License](LICENSE).
