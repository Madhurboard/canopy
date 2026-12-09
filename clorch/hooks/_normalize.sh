#!/usr/bin/env bash
# _normalize.sh - sourced by event_handler.sh / notify_handler.sh.
# Rewrites the hook payload of non-Claude agents into Claude Code's shape so the
# handlers only need one code path. Selected by CLORCH_AGENT (default: claude).
#   copilot      GitHub Copilot CLI (PascalCase events -> snake_case, mostly Claude-like)
#   antigravity  Google Antigravity CLI (camelCase: conversationId, toolCall{name,args}, ...)

AGENT="${CLORCH_AGENT:-claude}"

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

# Opt-in tracing: `touch ~/.local/share/clorch/debug` then watch ~/.local/share/clorch/debug.log
debug_trace() {
    local flag="${HOME}/.local/share/clorch/debug"
    [[ -f "$flag" ]] || return 0
    printf '%s agent=%s event=%s pid=%s ppid=%s input=%s\n' \
        "$(date -u +%H:%M:%S)" "$AGENT" "${CLORCH_EVENT:-?}" "$$" "$PPID" "${1:0:400}" \
        >> "${HOME}/.local/share/clorch/debug.log" 2>/dev/null || true
}
