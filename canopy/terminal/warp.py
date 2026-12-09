"""Warp terminal backend (generated from the Ghostty backend; tabs are listed in the Window menu).

Warp lacks an AppleScript dictionary, so tab creation uses
System Events menu clicks + keystrokes (requires Accessibility
permission for ``osascript``).  Falls back gracefully when
Accessibility is not granted.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile

log = logging.getLogger(__name__)


def _run_applescript(script: str) -> tuple[bool, str]:
    """Run AppleScript, return ``(success, stdout)``."""
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            log.debug("AppleScript stderr: %s", result.stderr.strip())
            return False, result.stderr.strip()
        return True, result.stdout.strip()
    except (subprocess.TimeoutExpired, OSError) as exc:
        log.debug("AppleScript failed: %s", exc)
        return False, str(exc)


class WarpBackend:
    """Warp backend — uses System Events AppleScript for tab control."""

    def get_tty_map(self) -> dict[str, str]:
        return {}

    def activate_tab(self, tab_ref: str) -> bool:
        return False

    def activate_by_name(self, name: str) -> bool:
        """Switch to a Warp tab whose title matches *name*.

        Warp lists open tabs as menu items at the bottom of the
        Window menu.  Clicking the item activates that tab.

        Performs exact match first, then substring match to handle
        titles like ``"✳ Claude Code"`` when searching for
        ``"Claude Code"``.
        """
        tab_names = self.list_tab_names()
        if not tab_names:
            return False

        # Exact match
        if name in tab_names:
            return self._click_window_menu_item(name)

        # Substring match (handles "✳ " prefix on the active tab)
        name_lower = name.lower()
        for tab in tab_names:
            if name_lower in tab.lower():
                return self._click_window_menu_item(tab)

        return False

    def list_tab_names(self) -> list[str]:
        """Return tab/window titles from the Warp Window menu.

        Warp appends tab titles after a separator at the bottom
        of the Window menu.  Standard menu items (Minimize, Zoom, …)
        are filtered out by checking against known system items.
        """
        script = '''
            tell application "System Events"
                tell process "Warp"
                    set menuItems to name of every menu item of menu "Window" of menu bar 1
                    set output to ""
                    repeat with itemName in menuItems
                        if itemName is not missing value then
                            set output to output & (itemName as text) & linefeed
                        end if
                    end repeat
                    return output
                end tell
            end tell
        '''
        ok, stdout = _run_applescript(script)
        if not ok or not stdout:
            return []

        # Known system menu items to skip
        system_items = {
            "missing value",
            "Minimize", "Minimize All", "Zoom", "Zoom All", "Fill", "Center",
            "Move & Resize", "Full Screen Tile", "Remove Window from Set",
            "Toggle Full Screen", "Show/Hide All Terminals",
            "Show Previous Tab", "Show Next Tab",
            "Move Tab to New Window", "Merge All Windows",
            "Zoom Split", "Select Previous Split", "Select Next Split",
            "Select Split", "Resize Split", "Return To Default Size",
            "Float on Top", "Use as Default",
            "Bring All to Front", "Arrange in Front",
        }
        return [
            line for line in stdout.strip().splitlines()
            if line and line not in system_items
        ]

    def _click_window_menu_item(self, menu_item: str) -> bool:
        """Click a specific item in the Warp Window menu."""
        safe = menu_item.replace("\\", "\\\\").replace('"', '\\"')
        script = f'''
            tell application "Warp" to activate
            tell application "System Events"
                tell process "Warp"
                    click menu item "{safe}" of menu "Window" of menu bar 1
                end tell
            end tell
        '''
        ok, _err = _run_applescript(script)
        if ok:
            log.debug("Warp: activated tab '%s' via Window menu", menu_item)
        return ok

    def bring_to_front(self) -> None:
        """Activate Warp and bring it to the foreground."""
        _run_applescript('tell application "Warp" to activate')

    def open_tab(self, command: str, *, title: str | None = None) -> bool:
        """Open a new Warp tab and run *command* in it.

        Strategy chain:
        1. AppleScript via System Events (needs Accessibility for osascript)
           — opens a tab in the current window.
        2. ``open -na Warp --args -e /bin/zsh -c …``
           — opens a new window (no Accessibility needed).

        Returns ``False`` only if both strategies fail.
        """
        if title:
            command = f"printf '\\033]0;{title}\\033\\\\' && {command}"
        if self._open_tab_applescript(command):
            return True
        log.debug("AppleScript tab failed, falling back to new window")
        return self._open_tab_new_window(command)

    def _open_tab_applescript(self, command: str) -> bool:
        """Try to open a tab via System Events menu click + keystroke."""
        fd, path = tempfile.mkstemp(prefix="canopy_tab_", suffix=".sh")
        try:
            os.write(fd, command.encode())
        finally:
            os.close(fd)

        source_cmd = f"source {path} && rm -f {path}"

        script = f'''
            set prevClip to the clipboard
            tell application "Warp" to activate
            delay 0.2
            tell application "System Events"
                tell process "Warp"
                    click menu item "New Tab" of menu "File" of menu bar 1
                    delay 0.3
                    set the clipboard to "{source_cmd}"
                    keystroke "v" using command down
                    delay 0.05
                    key code 36
                end tell
            end tell
            delay 0.1
            set the clipboard to prevClip
        '''
        ok, err = _run_applescript(script)
        if not ok:
            try:
                os.unlink(path)
            except OSError:
                pass
            log.debug("Warp AppleScript tab failed: %s", err)
            return False
        return True

    def _open_tab_new_window(self, command: str) -> bool:
        """Fallback: open a new Warp window with *command*."""
        try:
            subprocess.run(
                ["open", "-na", "Warp", "--args", "-e", "/bin/zsh", "-c", command],
                capture_output=True,
                timeout=5,
            )
            return True
        except (subprocess.TimeoutExpired, OSError) as exc:
            log.debug("Warp new window failed: %s", exc)
            return False

    def can_resolve_tabs(self) -> bool:
        return False

    def supports_control_mode(self) -> bool:
        return False


# ---- tab discovery by cycling Cmd+1..9 and reading the window title -------
import glob as _glob
import json as _json
import re as _re


def _norm(s: str) -> str:
    s = _re.sub(r"^[^\w]+", "", s or "").strip().lower()
    return _re.sub(r"\s+", " ", s)


def session_title_candidates(session_id: str) -> list[str]:
    """Titles Claude Code may show for this session: ai-title + recent prompts."""
    out: list[str] = []
    paths = _glob.glob(f"{os.path.expanduser('~')}/.claude/projects/*/{session_id}.jsonl")
    if not paths:
        return out
    try:
        with open(paths[0], "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 400_000))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return out
    prompts: list[str] = []
    for ln in lines:
        try:
            d = _json.loads(ln)
        except ValueError:
            continue
        if d.get("type") == "ai-title" and d.get("aiTitle"):
            out.insert(0, d["aiTitle"])
        elif d.get("type") == "user":
            c = (d.get("message") or {}).get("content")
            if isinstance(c, list):
                c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
            if isinstance(c, str) and c.strip() and not c.startswith("<"):
                prompts.append(c.strip())
    out = out[:1] + prompts[-3:][::-1]
    return [_norm(x)[:40] for x in out if _norm(x)]


def _title() -> str:
    ok, t = _run_applescript(
        'tell application "System Events" to tell process "Warp" to get title of window 1')
    return t if ok else ""


def _goto(n: int) -> None:
    _run_applescript(
        f'tell application "System Events" to tell process "Warp" to keystroke "{n}" using command down')


def focus_tab_by_titles(candidates: list[str], max_tabs: int = 9) -> bool:
    """Cycle Warp tabs (two attempts); stop on the tab whose title matches."""
    return _focus_once(candidates, max_tabs) or _focus_once(candidates, max_tabs)


def _focus_once(candidates: list[str], max_tabs: int = 9) -> bool:
    import time
    if not candidates:
        return False
    _run_applescript('tell application "Warp" to activate')
    time.sleep(0.4)
    origin = _norm(_title())
    prev = origin
    for n in range(1, max_tabs + 1):
        _goto(n)
        t = prev
        for _ in range(5):  # wait for Warp to update the window title
            time.sleep(0.12)
            t = _norm(_title())
            if t != prev:
                break
        prev = t
        if t and any(t.startswith(c[:25]) or c.startswith(t[:25]) for c in candidates):
            return True
    # not found: go back to where we started
    for n in range(1, max_tabs + 1):
        _goto(n)
        time.sleep(0.2)
        if _norm(_title()) == origin:
            break
    return False
