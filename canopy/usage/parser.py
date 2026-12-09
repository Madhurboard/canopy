"""JSONL session log parser with incremental tailing."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from canopy.usage.models import SessionUsage, TokenUsage

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
COPILOT_SESSIONS_DIR = Path.home() / ".copilot" / "session-state"


def parse_session_usage(
    path: Path,
    since: datetime | None = None,
    byte_offset: int = 0,
) -> tuple[SessionUsage | None, int]:
    """Parse a JSONL session file and extract token usage from assistant messages.

    Returns (SessionUsage or None if no data, new byte offset for next call).
    Starts reading from *byte_offset* for incremental polling.
    """
    try:
        file_size = path.stat().st_size
    except OSError:
        return None, byte_offset

    if file_size <= byte_offset:
        return None, byte_offset

    tokens = TokenUsage()
    model = ""
    message_count = 0
    session_id = path.stem

    try:
        with open(path, "r", errors="replace") as f:
            if byte_offset > 0:
                f.seek(byte_offset)
            for line in f:
                # Fast pre-filter: skip lines without assistant marker
                if '"assistant"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue

                # Navigate to message
                msg = entry.get("message")
                if not isinstance(msg, dict):
                    continue
                if msg.get("role") != "assistant":
                    continue

                # Timestamp filter
                if since is not None:
                    ts_str = entry.get("timestamp")
                    if ts_str:
                        try:
                            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                            if ts < since:
                                continue
                        except (ValueError, TypeError):
                            pass

                # Extract usage
                usage = msg.get("usage")
                if not isinstance(usage, dict):
                    continue

                msg_input = usage.get("input_tokens", 0)
                msg_cache_create = usage.get("cache_creation_input_tokens", 0)
                msg_cache_read = usage.get("cache_read_input_tokens", 0)
                tokens.input_tokens += msg_input
                tokens.output_tokens += usage.get("output_tokens", 0)
                tokens.cache_creation_input_tokens += msg_cache_create
                tokens.cache_read_input_tokens += msg_cache_read
                tokens.last_input = msg_input + msg_cache_create + msg_cache_read
                message_count += 1

                # Track model (use latest)
                msg_model = msg.get("model", "")
                if msg_model:
                    model = msg_model

            new_offset = f.tell()
    except OSError:
        return None, byte_offset

    if message_count == 0:
        return None, new_offset

    return SessionUsage(
        session_id=session_id,
        model=model,
        tokens=tokens,
        message_count=message_count,
    ), new_offset


def iter_today_jsonl_files() -> list[Path]:
    """Find all JSONL files modified today under ~/.claude/projects/."""
    if not CLAUDE_PROJECTS_DIR.is_dir():
        return []

    today_local = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_ts = today_local.timestamp()

    results: list[Path] = []
    try:
        for project_dir in CLAUDE_PROJECTS_DIR.iterdir():
            if not project_dir.is_dir():
                continue
            for jsonl_file in project_dir.glob("*.jsonl"):
                try:
                    if jsonl_file.stat().st_mtime >= today_ts:
                        results.append(jsonl_file)
                except OSError:
                    continue
    except OSError:
        pass

    return results


def parse_copilot_usage(
    path: Path,
    since: datetime | None = None,
    byte_offset: int = 0,
) -> tuple[SessionUsage | None, int]:
    """Parse a Copilot CLI ``events.jsonl`` file incrementally for token/cost usage.

    Returns (SessionUsage or None if no new usage data, new byte offset).
    """
    try:
        file_size = path.stat().st_size
    except OSError:
        return None, byte_offset

    if file_size <= byte_offset:
        return None, byte_offset

    tokens = TokenUsage()
    model = ""
    message_count = 0
    direct_cost = 0.0
    session_id = path.parent.name

    try:
        with open(path, "r", errors="replace") as f:
            if byte_offset > 0:
                f.seek(byte_offset)
            for line in f:
                if (
                    '"session.usage_record"' not in line
                    and '"session.model_change"' not in line
                    and '"session.auto_mode_resolved"' not in line
                ):
                    continue
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue

                etype = entry.get("type")
                data = entry.get("data")
                if not isinstance(data, dict):
                    continue

                if etype == "session.model_change":
                    m = data.get("newModel", "")
                    if m:
                        model = m
                    continue
                if etype == "session.auto_mode_resolved":
                    m = data.get("chosenModel", "")
                    if m:
                        model = m
                    continue

                if etype != "session.usage_record":
                    continue

                if since is not None:
                    ts_str = entry.get("timestamp")
                    if ts_str:
                        try:
                            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                            if ts < since:
                                continue
                        except (ValueError, TypeError):
                            pass

                usage = data.get("usage")
                if not isinstance(usage, dict):
                    continue

                u_model = usage.get("model", "")
                if u_model:
                    model = u_model

                cu = usage.get("copilotUsage")
                if not isinstance(cu, dict):
                    continue

                turn_input = 0
                turn_cache_write = 0
                turn_cache_read = 0
                turn_output = 0
                for td in cu.get("tokenDetails") or []:
                    if not isinstance(td, dict):
                        continue
                    ttype = td.get("tokenType", "")
                    count = int(td.get("tokenCount") or 0)
                    if ttype == "input":
                        turn_input += count
                    elif ttype == "cache_write":
                        turn_cache_write += count
                    elif ttype == "cache_read":
                        turn_cache_read += count
                    elif ttype == "output":
                        turn_output += count

                tokens.input_tokens += turn_input
                tokens.cache_creation_input_tokens += turn_cache_write
                tokens.cache_read_input_tokens += turn_cache_read
                tokens.output_tokens += turn_output
                tokens.last_input = turn_input + turn_cache_write + turn_cache_read
                message_count += 1

                nano_aiu = cu.get("totalNanoAiu")
                if isinstance(nano_aiu, (int, float)) and nano_aiu > 0:
                    direct_cost += float(nano_aiu) / 1_000_000_000.0

            new_offset = f.tell()
    except OSError:
        return None, byte_offset

    if message_count == 0:
        return None, new_offset

    return SessionUsage(
        session_id=session_id,
        model=model,
        tokens=tokens,
        message_count=message_count,
        direct_cost=direct_cost,
    ), new_offset


def iter_today_copilot_files() -> list[Path]:
    """Find all Copilot ``events.jsonl`` files modified today."""
    if not COPILOT_SESSIONS_DIR.is_dir():
        return []

    today_local = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_ts = today_local.timestamp()

    results: list[Path] = []
    try:
        for session_dir in COPILOT_SESSIONS_DIR.iterdir():
            if not session_dir.is_dir():
                continue
            events = session_dir / "events.jsonl"
            try:
                if events.is_file() and events.stat().st_mtime >= today_ts:
                    results.append(events)
            except OSError:
                continue
    except OSError:
        pass

    return results
