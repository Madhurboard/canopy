"""Environment diagnostics for Canopy (`canopy doctor`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from canopy import __version__
from canopy.config import CLAUDE_SETTINGS_PATH, HOOKS_DATA_DIR, STATE_DIR
from canopy.hooks.installer import (
    ANTIGRAVITY_HOOKS_PATH,
    COPILOT_HOOKS_PATH,
    _ANTIGRAVITY_KEY,
    _MARKERS,
    _SCRIPTS,
)


@dataclass
class CheckResult:
    """Single diagnostic check outcome."""

    status: str  # "OK", "WARN", "FAIL", "INFO"
    label: str
    detail: str
    fix: str = ""


def _read_json(path: Path) -> tuple[dict | None, str | None]:
    """Read and parse a JSON file, returning (data, error_message)."""
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, str(exc)


def _tmux_version() -> str:
    """Return tmux version string, or empty if unavailable."""
    try:
        out = subprocess.check_output(
            ["tmux", "-V"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        return out.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _has_claude_hooks(settings: dict) -> bool:
    """Return True if any Claude Code hook rule references Canopy/canopy."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    for rules in hooks.values():
        if not isinstance(rules, list):
            continue
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            for entry in rule.get("hooks", []):
                if isinstance(entry, dict) and any(m in entry.get("command", "") for m in _MARKERS):
                    return True
    return False


def _check_core() -> list[CheckResult]:
    results: list[CheckResult] = []
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 10):
        results.append(CheckResult("OK", "Python", f"{py_ver} ({sys.executable})"))
    else:
        results.append(CheckResult("FAIL", "Python", f"{py_ver} (< 3.10)", "Install Python 3.10+"))

    jq_path = shutil.which("jq")
    if jq_path:
        results.append(CheckResult("OK", "jq", jq_path))
    else:
        results.append(
            CheckResult(
                "FAIL",
                "jq",
                "not found (required by hook scripts)",
                "brew install jq  # or apt install jq",
            )
        )

    tmux_path = shutil.which("tmux")
    if tmux_path:
        ver = _tmux_version() or "installed"
        results.append(CheckResult("OK", "tmux", f"{ver} ({tmux_path})"))
    else:
        results.append(
            CheckResult(
                "WARN",
                "tmux",
                "not found (workspace stage, preview, and send-keys disabled)",
                "brew install tmux  # or apt install tmux",
            )
        )
    return results


def _check_hook_scripts() -> CheckResult:
    missing = [s for s in _SCRIPTS if not (HOOKS_DATA_DIR / s).is_file()]
    not_exec = [
        s for s in _SCRIPTS
        if (HOOKS_DATA_DIR / s).is_file() and not os.access(HOOKS_DATA_DIR / s, os.X_OK)
    ]
    if missing:
        return CheckResult(
            "WARN",
            "Hook scripts",
            f"missing in {HOOKS_DATA_DIR}: {', '.join(missing)}",
            "canopy init",
        )
    if not_exec:
        return CheckResult(
            "FAIL",
            "Hook scripts",
            f"not executable in {HOOKS_DATA_DIR}: {', '.join(not_exec)}",
            "canopy init",
        )
    return CheckResult("OK", "Hook scripts", f"present & executable ({HOOKS_DATA_DIR})")


def _check_claude() -> list[CheckResult]:
    present = bool(shutil.which("claude") or CLAUDE_SETTINGS_PATH.parent.is_dir())
    if not present:
        return [CheckResult("INFO", "Claude Code", "not detected")]

    if not CLAUDE_SETTINGS_PATH.is_file():
        return [
            CheckResult(
                "WARN",
                "Claude Code hooks",
                f"{CLAUDE_SETTINGS_PATH} not found",
                "canopy init",
            )
        ]

    data, err = _read_json(CLAUDE_SETTINGS_PATH)
    if err or data is None:
        return [
            CheckResult(
                "FAIL",
                "Claude Code settings",
                f"invalid JSON in {CLAUDE_SETTINGS_PATH}: {err}",
            )
        ]

    results: list[CheckResult] = []
    if _has_claude_hooks(data):
        results.append(CheckResult("OK", "Claude Code hooks", str(CLAUDE_SETTINGS_PATH)))
    else:
        results.append(
            CheckResult(
                "WARN",
                "Claude Code hooks",
                "not installed",
                "canopy init",
            )
        )

    sl_cmd = ((data.get("statusLine") or {}).get("command") or "")
    if "canopy.limits" in sl_cmd:
        results.append(CheckResult("OK", "Claude plan limits", "statusLine wrapper enabled"))
    else:
        results.append(
            CheckResult(
                "INFO",
                "Claude plan limits",
                "optional 5h/weekly quota bar not wrapped",
                "canopy limits-setup",
            )
        )
    return results


def _check_copilot() -> CheckResult:
    copilot_dir = COPILOT_HOOKS_PATH.parent.parent
    present = bool(shutil.which("copilot") or copilot_dir.is_dir())
    if not present:
        return CheckResult("INFO", "Copilot CLI", "not detected")
    if not COPILOT_HOOKS_PATH.is_file():
        return CheckResult(
            "INFO",
            "Copilot CLI hooks",
            "detected, hooks not installed",
            "canopy init --agent copilot",
        )
    _, err = _read_json(COPILOT_HOOKS_PATH)
    if err:
        return CheckResult("FAIL", "Copilot CLI hooks", f"invalid JSON: {err}")
    return CheckResult("OK", "Copilot CLI hooks", str(COPILOT_HOOKS_PATH))


def _check_copilot_quota() -> CheckResult:
    from canopy.quota import COPILOT_HINT, copilot_enabled

    if copilot_enabled():
        return CheckResult("OK", "Copilot quota", "token configured")
    return CheckResult("INFO", "Copilot quota", "no token, header shows no quota", COPILOT_HINT)


def _check_antigravity() -> CheckResult:
    agy_bin = shutil.which("agy") or (
        str(Path.home() / ".gemini" / "bin" / "agy")
        if (Path.home() / ".gemini" / "bin" / "agy").is_file()
        else None
    )
    if not agy_bin and not ANTIGRAVITY_HOOKS_PATH.is_file():
        return CheckResult("INFO", "Antigravity CLI", "not detected")
    if not ANTIGRAVITY_HOOKS_PATH.is_file():
        return CheckResult(
            "INFO",
            "Antigravity hooks",
            "detected, hooks not installed",
            "canopy init --agent antigravity",
        )
    data, err = _read_json(ANTIGRAVITY_HOOKS_PATH)
    if err or data is None:
        return CheckResult("FAIL", "Antigravity hooks", f"invalid JSON: {err}")
    if _ANTIGRAVITY_KEY in data:
        return CheckResult("OK", "Antigravity hooks", str(ANTIGRAVITY_HOOKS_PATH))
    return CheckResult(
        "INFO",
        "Antigravity hooks",
        "detected, canopy entry missing",
        "canopy init --agent antigravity",
    )


def _check_platform() -> list[CheckResult]:
    results: list[CheckResult] = []
    if sys.platform == "darwin" and Path("/Applications/Warp.app").is_dir():
        results.append(
            CheckResult(
                "INFO",
                "Warp (macOS)",
                "if using non-tmux Warp tabs, grant Terminal/Warp Accessibility access",
            )
        )
    state_count = len(list(STATE_DIR.glob("*.json"))) if STATE_DIR.is_dir() else 0
    results.append(
        CheckResult(
            "INFO",
            "State dir",
            f"{STATE_DIR} ({state_count} session file(s))",
        )
    )
    return results


def run_doctor() -> int:
    """Run all diagnostic checks, print report, and return exit code (0 or 1)."""
    checks: list[CheckResult] = [
        *_check_core(),
        _check_hook_scripts(),
        *_check_claude(),
        _check_copilot(),
        _check_copilot_quota(),
        _check_antigravity(),
        *_check_platform(),
    ]

    badges = {
        "OK": "[OK]  ",
        "WARN": "[WARN]",
        "FAIL": "[FAIL]",
        "INFO": "[INFO]",
    }

    print(f"▲ Canopy {__version__} doctor\n")
    for item in checks:
        print(f"  {badges[item.status]} {item.label:<20} {item.detail}")

    fixes = [c for c in checks if c.fix]
    fails = [c for c in checks if c.status == "FAIL"]
    warns = [c for c in checks if c.status == "WARN"]

    if fixes:
        print("\nSuggested next steps:")
        seen: set[str] = set()
        for item in fixes:
            if item.fix not in seen:
                seen.add(item.fix)
                print(f"  {item.fix}")

    print(f"\nSummary: {len(fails)} failed, {len(warns)} warning(s)")
    return 1 if fails else 0
