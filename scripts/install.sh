#!/usr/bin/env bash
# Canopy installer for macOS (also works on Linux with apt/dnf-installed deps).
#
#   curl -fsSL https://raw.githubusercontent.com/Madhurboard/canopy/main/scripts/install.sh | bash
#   ... | bash -s -- --agents all        # claude, copilot and antigravity hooks
#   ... | bash -s -- --dry-run           # print what would happen
set -euo pipefail

REPO="git+https://github.com/Madhurboard/canopy.git"
AGENTS="auto"
DRY=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --agents) ;;
    claude|copilot|antigravity|all|auto) AGENTS="$arg" ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
  esac
done

say() { printf '\033[1;32m▲\033[0m %s\n' "$*"; }
run() { if [[ $DRY -eq 1 ]]; then printf '  [dry-run] %s\n' "$*"; else "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }

say "Installing Canopy"

# 1. Homebrew (macOS)
if [[ "$(uname)" == "Darwin" ]] && ! have brew; then
  say "Homebrew is required: https://brew.sh  (install it, then re-run this script)"
  exit 1
fi

pkg_install() {
  if have brew; then run brew install "$@"
  elif have apt-get; then run sudo apt-get install -y "$@"
  elif have dnf; then run sudo dnf install -y "$@"
  else say "Please install: $*"; exit 1; fi
}

# 2. System dependencies: tmux (workspace), jq (hooks), pipx (install), Python >= 3.10
have tmux || pkg_install tmux
have jq   || pkg_install jq
if ! have python3 || ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  pkg_install python@3.12 2>/dev/null || pkg_install python3
fi
have pipx || pkg_install pipx
run pipx ensurepath >/dev/null 2>&1 || true

# 3. Canopy itself (always the latest from GitHub)
run pipx install --force "$REPO"
export PATH="$HOME/.local/bin:$PATH"

# 4. Hooks: Canopy learns about sessions through each agent's hook system
agents=()
if [[ "$AGENTS" == "auto" ]]; then
  { have claude   || [[ -d "$HOME/.claude"  ]]; } && agents+=(claude)
  { have copilot  || [[ -d "$HOME/.copilot" ]]; } && agents+=(copilot)
  { have agy      || [[ -x "$HOME/.gemini/bin/agy" ]]; } && agents+=(antigravity)
  [[ ${#agents[@]} -eq 0 ]] && agents=(claude)
else
  agents=("$AGENTS")
fi
args=()
for a in "${agents[@]}"; do args+=(--agent "$a"); done
say "Installing hooks for: ${agents[*]}"
run canopy init "${args[@]}"

say "Done. Start it with:  canopy"
say "Restart running Claude Code / Copilot / Antigravity sessions so they load the hooks."
