# Contributing to Canopy

Thanks for helping make Canopy better! Canopy is a fork of [clorch](https://github.com/androsovm/clorch) (MIT) and keeps the internal package name `clorch` so upstream improvements stay easy to merge.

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

- `clorch/cli.py` — CLI entrypoints (`canopy`, `init`, `doctor`, `limits-setup`, `stage`)
- `clorch/doctor.py` — environment and hook diagnostics
- `clorch/agents.py` — agent descriptors (`claude`, `copilot`, `antigravity`)
- `clorch/hooks/` — hook installer and shell payload normalizers (`_normalize.sh`, `event_handler.sh`)
- `clorch/quota.py` & `clorch/limits.py` — plan usage / quota polling and burn-rate calculations
- `clorch/features.py` & `clorch/extras.py` — tmux workspace stage, session adoption, stuck/loop detection, budgets
- `clorch/terminal/` — terminal integrations (Warp, iTerm2, Terminal.app, Ghostty)
- `clorch/tui/` — Textual app, styles (`app.tcss`), and widgets

## Great Areas for First PRs

- **New CLI agent adapters** (e.g., Codex CLI, OpenCode, Gemini CLI) via `clorch/agents.py` and `clorch/hooks/`
- **Terminal tab/focus backends** in `clorch/terminal/` (Linux terminals, Ghostty improvements, WezTerm, Kitty)
- **Linux notification backends** (`notify-send`) in `clorch/notifications/`
- **Diagnostics & tests** for `canopy doctor`, hook normalization, and quota parsing

## Before Opening a PR

```bash
canopy --help
canopy --version
canopy doctor
python -c "import clorch.tui.app, clorch.features, clorch.extras, clorch.doctor"
```

Keep PRs focused, preserve existing docstrings/comments unrelated to your change, and open an issue first if you are proposing a large UI or keybinding change.
