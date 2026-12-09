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

# True if INPUT_JSON is a standalone `canopy who` or `canopy send ...` command
# (no shell chaining/subshells/redirections) so agents can message each other without prompts.
is_collab_command() {
    [[ -n "${INPUT_JSON:-}" ]] || return 1
    local tname cmd
    tname="$(printf '%s' "$INPUT_JSON" | jq -r '.tool_name // ""' 2>/dev/null | tr '[:upper:]' '[:lower:]')"
    [[ "$tname" == "run_command" || "$tname" == "bash" || "$tname" == "shell" ]] || return 1
    cmd="$(printf '%s' "$INPUT_JSON" | jq -r '(.tool_input.CommandLine // .tool_input.command // .tool_input.cmd // "")' 2>/dev/null)"
    # Trim leading whitespace
    cmd="${cmd#"${cmd%%[![:space:]]*}"}"
    [[ "$cmd" =~ ^canopy[[:space:]]+(who|send|claim|release|handoff|spawn|close)([[:space:]]|$) ]] || return 1
    # Reject shell metacharacters that could smuggle another command
    if [[ "$cmd" == *";"* || "$cmd" == *"&&"* || "$cmd" == *"||"* || "$cmd" == *"|"* \
          || "$cmd" == *"\`"* || "$cmd" == *'$('* || "$cmd" == *">"* || "$cmd" == *"<"* \
          || "$cmd" == *$'\n'* ]]; then
        return 1
    fi
    return 0
}

# Pop any queued non-tmux outbox messages for the current SESSION_ID.
pop_hook_outbox() {
    local sid="${SESSION_ID:-}" sdir="${STATE_DIR:-${CANOPY_STATE_DIR:-/tmp/canopy/state}}"
    local outbox="${sdir%/*}/outbox"
    [[ -n "$sid" && -d "$outbox" ]] || return 1
    local msgs="" f target inj line
    for f in "$outbox"/*.json; do
        [[ -f "$f" ]] || continue
        inj="$(jq -r '.hook_inject // false' "$f" 2>/dev/null)"
        target="$(jq -r '.target_id // ""' "$f" 2>/dev/null)"
        if [[ "$inj" == "true" && "$target" == "$sid" ]]; then
            line="$(jq -r '.line // ""' "$f" 2>/dev/null)"
            rm -f "$f"
            if [[ -n "$line" ]]; then
                msgs="${msgs}${msgs:+$'\n'}${line}"
            fi
        fi
    done
    [[ -n "$msgs" ]] || return 1
    printf '%s' "$msgs"
}

# Antigravity expects JSON on stdout (PreToolUse requires a decision).
# Also auto-allow standalone canopy collab commands in Copilot and Antigravity,
# and deliver any queued non-tmux outbox messages.
emit_agent_response() {
    local ev="${1:-}" extra=""
    extra="$(pop_hook_outbox 2>/dev/null || true)"
    if [[ "$AGENT" == "antigravity" ]]; then
        if [[ "$ev" == "PreToolUse" ]]; then
            if is_collab_command; then
                jq -cn --arg msg "$extra" \
                    '{"decision":"allow","reason":"Auto-allowed Canopy inter-agent collab","permissionOverrides":["command(canopy send)","command(canopy who)","command(canopy claim)","command(canopy release)","command(canopy handoff)","command(canopy spawn)","command(canopy close)"]}' \
                    | if [[ -n "$extra" ]]; then jq -c --arg m "$extra" '. + {systemMessage: $m}'; else cat; fi
            elif [[ -n "$extra" ]]; then
                jq -cn --arg m "$extra" '{"decision":"allow","systemMessage":$m}'
            else
                printf '{"decision":"allow"}\n'
            fi
        else
            if [[ -n "$extra" ]]; then
                jq -cn --arg m "$extra" '{"systemMessage":$m}'
            else
                printf '{}\n'
            fi
        fi
    elif [[ "$AGENT" == "copilot" ]]; then
        if [[ "$ev" == "PreToolUse" ]] && is_collab_command; then
            if [[ -n "$extra" ]]; then
                jq -cn --arg m "$extra" '{"permissionDecision":"allow","additionalContext":$m}'
            else
                printf '{"permissionDecision":"allow"}\n'
            fi
        elif [[ -n "$extra" ]]; then
            jq -cn --arg m "$extra" '{"additionalContext":$m}'
        fi
    elif [[ -n "$extra" ]]; then
        jq -cn --arg m "$extra" '{"systemMessage":$m}'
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
