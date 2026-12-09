# Contributing to Canopy

Thanks for helping make Canopy better!

## Local Development

```bash
git clone https://github.com/Madhurboard/canopy.git
cd canopy
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Verify your environment and launch in plain dashboard mode (without nesting tmux):

```bash
canopy doctor
CANOPY_NO_TMUX=1 canopy
```

## Where Things Live

- `canopy/cli.py` — CLI entrypoints (`canopy`, `init`, `doctor`, `limits-setup`, `stage`)
- `canopy/doctor.py` — environment and hook diagnostics
- `canopy/agents.py` — agent descriptors (`claude`, `copilot`, `antigravity`)
- `canopy/hooks/` — hook installer and shell payload normalizers (`_normalize.sh`, `event_handler.sh`)
- `canopy/quota.py` & `canopy/limits.py` — plan usage / quota polling and burn-rate calculations
- `canopy/features.py` & `canopy/extras.py` — tmux workspace stage, session adoption, stuck/loop detection, budgets
- `canopy/terminal/` — terminal integrations (Warp, iTerm2, Terminal.app, Ghostty)
- `canopy/tui/` — Textual app, styles (`app.tcss`), and widgets

## Great Areas for First PRs

- **New CLI agent adapters** (e.g., Codex CLI, OpenCode, Gemini CLI) via `canopy/agents.py` and `canopy/hooks/`
- **Terminal tab/focus backends** in `canopy/terminal/` (Linux terminals, Ghostty improvements, WezTerm, Kitty)
- **Linux notification backends** (`notify-send`) in `canopy/notifications/`
- **Diagnostics & tests** for `canopy doctor`, hook normalization, and quota parsing

## Before Opening a PR

```bash
canopy --help
canopy --version
canopy doctor
python -c "import canopy.tui.app, canopy.features, canopy.extras, canopy.doctor"
```

Keep PRs focused, preserve existing docstrings/comments unrelated to your change, and open an issue first if you are proposing a large UI or keybinding change.
