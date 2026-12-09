#!/usr/bin/env bash
# _normalize.sh - sourced by event_handler.sh / notify_handler.sh.
# Rewrites the hook payload of non-Claude agents into Claude Code's shape so the
# handlers only need one code path. Selected by CANOPY_AGENT (default: claude).
#   copilot      GitHub Copilot CLI (PascalCase events -> snake_case, mostly Claude-like)
#   antigravity  Google Antigravity CLI (camelCase: conversationId, toolCall{name,args}, ...)

AGENT="${CANOPY_AGENT:-claude}"

normalize_input() {
    case "$AGENT" in
        copilot)
            printf '%s' "$1" | jq -c '
                .session_id = (.session_id // .sessionId) |
                .tool_name = (.tool_name // .toolName) |
                .tool_input = (.tool_input // .toolArgs) |
                .message = (.message // .title // "")
            ' 2>/dev/null || printf '%s' "$1"
            ;;
        antigravity)
            printf '%s' "$1" | jq -c '
                .session_id = .conversationId |
                .cwd = (if (.cwd // "") != "" then .cwd else ((.workspacePaths // [])[0] // "") end) |
                .model = (.modelName // "unknown") |
                .tool_name = (.toolCall.name // null) |
                .tool_input = (.toolCall.args // null)
            ' 2>/dev/null || printf '%s' "$1"
            ;;
        *)
            printf '%s' "$1"
            ;;
    esac
}

# Antigravity expects JSON on stdout (PreToolUse requires a decision).
emit_agent_response() {
    if [[ "$AGENT" == "antigravity" ]]; then
        if [[ "${1:-}" == "PreToolUse" ]]; then
            printf '{"decision":"allow"}\n'
        else
            printf '{}\n'
        fi
    fi
}

# Opt-in tracing: `touch ~/.local/share/canopy/debug` then watch ~/.local/share/canopy/debug.log
debug_trace() {
    local flag="${HOME}/.local/share/canopy/debug"
    [[ -f "$flag" ]] || return 0
    printf '%s agent=%s event=%s pid=%s ppid=%s input=%s\n' \
        "$(date -u +%H:%M:%S)" "$AGENT" "${CANOPY_EVENT:-?}" "$$" "$PPID" "${1:0:400}" \
        >> "${HOME}/.local/share/canopy/debug.log" 2>/dev/null || true
}

# Copilot runs each hook through a short-lived `sh -c` wrapper, so $PPID is a process that
# is gone seconds later (the dashboard would then treat the session as dead). Walk up to the
# first ancestor that is not one of our own scripts or a plain shell: the real agent process.
# Claude Code and Antigravity call the hook directly, so $PPID is already right for them.
resolve_agent_pid() {
    AGENT_PID="$PPID"
    [[ "$AGENT" == "copilot" ]] || return 0
    local pid="$PPID" cmd i
    for i in 1 2 3 4 5 6 7 8; do
        cmd="$(ps -p "$pid" -o command= 2>/dev/null)" || return 0
        [[ -n "$cmd" ]] || return 0
        if [[ "$cmd" != *canopy/hooks* && "$cmd" != *"CANOPY_AGENT="* \
              && ! "$cmd" =~ ^(/[^ ]*/)?(sh|bash|zsh|dash)( |$) ]]; then
            AGENT_PID="$pid"
            return 0
        fi
        pid="$(ps -p "$pid" -o ppid= 2>/dev/null | tr -d ' ')"
        [[ -n "$pid" && "$pid" -gt 1 ]] || return 0
    done
}
