"""Plan quota for the non-Claude agents, shown next to Claude's limits in the header.

Every provider returns the same shape the Claude limits use so the header can render
them identically::

    {"five_hour": {"used_percentage": 12.0, "resets_at": <epoch>},
     "seven_day": {...},
     "month":     {"used_percentage": 40.0, "resets_at": <epoch>, "detail": "120/300"}}

Fetching shells out or hits the network, so :class:`QuotaPoller` does it on a daemon
thread and the UI only ever reads the cached result.

Credentials: Antigravity needs none (``agy usage`` uses its own login). Copilot quota is
only fetched when you opt in by setting ``CANOPY_COPILOT_TOKEN`` or by putting a token in
``~/.config/canopy/copilot_token``; Canopy never goes looking for tokens in your keychain,
``gh`` or other tools' config files.
"""
from __future__ import annotations

import json
import os
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

AGY_TTL = 60.0
COPILOT_TTL = 300.0

_WINDOW_KEYS = {"5h": "five_hour", "weekly": "seven_day"}


def _iso_to_epoch(value: str | None) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


# ------------------------------------------------------------------
# Antigravity: `agy usage --json`
# ------------------------------------------------------------------

def parse_agy_usage(payload: dict) -> dict | None:
    """Pick the 5h / weekly buckets (most-used model group wins) from `agy usage --json`."""
    try:
        groups = payload["command"]["data"]["groups"]
    except (KeyError, TypeError):
        return None
    out: dict[str, dict] = {}
    for group in groups or []:
        for b in group.get("buckets", []):
            key = _WINDOW_KEYS.get(b.get("window"))
            rem = b.get("remaining_fraction")
            if not key or rem is None:
                continue
            used = max(0.0, min(100.0, (1.0 - float(rem)) * 100.0))
            cur = out.get(key)
            if cur is None or used > cur["used_percentage"]:
                out[key] = {
                    "used_percentage": used,
                    "resets_at": _iso_to_epoch(b.get("reset_time")),
                    "detail": group.get("name", ""),
                }
    return out or None


def fetch_antigravity() -> dict | None:
    from canopy.agents import agy_path

    agy = agy_path()
    if not agy:
        return None
    try:
        r = subprocess.run([agy, "usage", "--json"], capture_output=True, text=True, timeout=20)
        return parse_agy_usage(json.loads(r.stdout))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# ------------------------------------------------------------------
# GitHub Copilot: premium-request allowance (monthly), opt-in
# ------------------------------------------------------------------

def parse_copilot_user(data: dict) -> dict | None:
    snaps = data.get("quota_snapshots") or {}
    prem = snaps.get("premium_interactions")
    if not isinstance(prem, dict) or prem.get("unlimited"):
        return None
    pct_left = prem.get("percent_remaining")
    ent, rem = prem.get("entitlement"), prem.get("remaining")
    if pct_left is None and ent:
        pct_left = 100.0 * float(rem or 0) / float(ent)
    if pct_left is None:
        return None
    detail = f"{int(ent) - int(rem)}/{int(ent)}" if ent and rem is not None else ""
    return {"month": {
        "used_percentage": max(0.0, min(100.0, 100.0 - float(pct_left))),
        "resets_at": _iso_to_epoch(data.get("quota_reset_date_utc") or data.get("quota_reset_date")),
        "detail": detail,
    }}


COPILOT_TOKEN_FILE = Path.home() / ".config" / "canopy" / "copilot_token"
COPILOT_HINT = "set CANOPY_COPILOT_TOKEN or ~/.config/canopy/copilot_token"


def copilot_token() -> str | None:
    """Token from the env var, else the explicit Canopy token file (the TUI often has no shell env)."""
    token = os.environ.get("CANOPY_COPILOT_TOKEN", "").strip()
    if token:
        return token
    try:
        return COPILOT_TOKEN_FILE.read_text().strip() or None
    except OSError:
        return None


def copilot_enabled() -> bool:
    return copilot_token() is not None


def fetch_copilot() -> dict | None:
    token = copilot_token()
    if not token:
        return {"hint": COPILOT_HINT}
    url = "https://api.github.com/copilot_internal/user"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"token {token}", "Accept": "application/json",
                 "User-Agent": "canopy"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return parse_copilot_user(json.load(resp)) or {"hint": "no premium quota data"}
    except urllib.error.HTTPError as e:
        return {"hint": f"GitHub API HTTP {e.code} (check token)"}
    except ssl.SSLError:
        return _fetch_copilot_curl(url, token)
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError):
            return _fetch_copilot_curl(url, token)
        return {"hint": "GitHub API unreachable"}
    except (OSError, ValueError):
        return {"hint": "GitHub API unreachable"}


def _fetch_copilot_curl(url: str, token: str) -> dict | None:
    """Python's CA bundle may lack a corporate proxy root; curl uses the system trust store."""
    # config on stdin keeps the token out of the process list
    cfg = (f'url = "{url}"\nheader = "Authorization: token {token}"\n'
           'header = "Accept: application/json"\nheader = "User-Agent: canopy"\n'
           'silent\nmax-time = 15\nwrite-out = "\\n%{http_code}"\n')
    try:
        r = subprocess.run(["curl", "-K", "-"], input=cfg, capture_output=True, text=True, timeout=20)
        body, _, code = r.stdout.rpartition("\n")
        if code != "200":
            return {"hint": f"GitHub API HTTP {code} (check token)" if code.isdigit() and code != "000"
                    else "GitHub API unreachable"}
        return parse_copilot_user(json.loads(body)) or {"hint": "no premium quota data"}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"hint": "GitHub API unreachable"}


# ------------------------------------------------------------------
# Background poller
# ------------------------------------------------------------------

class QuotaPoller:
    """Refreshes each provider on a daemon thread; ``get`` never blocks."""

    PROVIDERS = {
        "antigravity": (fetch_antigravity, AGY_TTL),
        "copilot": (fetch_copilot, COPILOT_TTL),
    }

    def __init__(self) -> None:
        self._data: dict[str, dict | None] = {}
        self._fetched: dict[str, float] = {}
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def get(self, agent: str) -> dict | None:
        fetch, ttl = self.PROVIDERS[agent]
        with self._lock:
            stale = time.time() - self._fetched.get(agent, 0.0) > ttl
            if stale and agent not in self._busy:
                self._busy.add(agent)
                threading.Thread(target=self._run, args=(agent, fetch), daemon=True).start()
            return self._data.get(agent)

    def _run(self, agent: str, fetch) -> None:
        try:
            result = fetch()
        except Exception:
            result = None
        with self._lock:
            if result is not None or agent not in self._data:
                self._data[agent] = result  # keep the last good value on a transient failure
            self._fetched[agent] = time.time()
            self._busy.discard(agent)
