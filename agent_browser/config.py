from __future__ import annotations

import os
import sys
from pathlib import Path

IS_DARWIN = sys.platform == "darwin"

from agent_browser.identity import (
    SESSION_ID_RE as SESSION_ID_RE,
)
from agent_browser.identity import (
    resolve_session_id,
    session_source,
)
from agent_browser.identity import (
    sanitize_session_id as sanitize_session_id,
)

TOOL_NAME = "agent-browser-cli"
VERSION = "2.0.0"
HOME = Path.home()

def _infer_windows_home() -> Path:
    explicit = os.environ.get("AGENT_BROWSER_WINDOWS_HOME")
    if explicit:
        return Path(explicit)
    users_root = Path("/mnt/c/Users")
    preferred = [
        os.environ.get("AGENT_BROWSER_WINDOWS_USER"),
        os.environ.get("USERNAME"),
        os.environ.get("USER"),
        HOME.name]
    if users_root.is_dir():
        entries = [p for p in users_root.iterdir() if p.is_dir()]
        for name in preferred:
            if not name:
                continue
            for entry in entries:
                if entry.name.lower() == str(name).lower():
                    return entry
    return users_root / HOME.name


STATE_DIR = Path(os.environ.get("AGENT_BROWSER_STATE_DIR", str(HOME / ".local/share/agent-browser-cli")))
# Per-session state isolation: refs/events/bindings live under a session
# subdirectory so concurrent agents don't clobber each other's sticky tab and
# element refs. Tab ownership and leases stay global (shared browser resource).
# SESSION_ID is sanitized here so the path is safe even on direct import;
# _entry.py additionally hard-fails on a malformed AB_SESSION_ID for CLI UX.
_SESSION_SOURCE = session_source()
try:
    SESSION_ID = resolve_session_id()
except ValueError:
    # Direct imports remain path-safe. The CLI entry point reports malformed
    # explicit IDs as a user-facing validation error before importing config.
    SESSION_ID = resolve_session_id("")
os.environ.setdefault("AB_SESSION_ID", SESSION_ID)
os.environ.setdefault("AB_SESSION_SOURCE", _SESSION_SOURCE)
SESSION_DIR = STATE_DIR / "sessions" / SESSION_ID
STATE_DB_FILE = STATE_DIR / "state.sqlite3"
ARTIFACT_DIR = Path(
    os.environ.get("AGENT_BROWSER_ARTIFACT_DIR", str(HOME / ".local/share/codex-cli-artifacts/agent-browser"))
)
BRIDGE_PORT = int(os.environ.get("AGENT_BROWSER_BRIDGE_PORT", "19222"))
CHROME_PORT = int(os.environ.get("AGENT_BROWSER_CHROME_PORT", "19221"))
# FACADE_PORT: the port facades use by default when --port is not explicit.
# If AGENT_BROWSER_CHROME_PORT is set to a non-default value, prefer it (direct CDP);
# otherwise fall back to BRIDGE_PORT (managed bridge proxy).
FACADE_PORT = CHROME_PORT if os.environ.get("AGENT_BROWSER_CHROME_PORT") else BRIDGE_PORT
WINDOWS_HOME = _infer_windows_home()
WINDOWS_USER = WINDOWS_HOME.name
if IS_DARWIN:
    _default_chrome_root = HOME / "Library/Application Support/agent-browser-cli/chrome-for-testing"
    _default_chrome_profile = HOME / "Library/Application Support/agent-browser-cli/CodexChrome"
else:
    _default_chrome_root = WINDOWS_HOME / "AppData/Local/agent-browser-cli/chrome-for-testing"
    _default_chrome_profile = WINDOWS_HOME / "AppData/Local/CodexChrome"
CHROME_BINARY_ROOT = Path(os.environ.get("AGENT_BROWSER_CHROME_BINARY_ROOT", str(_default_chrome_root)))
CHROME_PROFILE = Path(os.environ.get("AGENT_BROWSER_CHROME_PROFILE", str(_default_chrome_profile)))
PACKAGE_EXTENSION_DIR = Path(__file__).resolve().parent / "extension"
EXTENSION_DIR = Path(os.environ.get("AGENT_BROWSER_EXTENSION_DIR", str(PACKAGE_EXTENSION_DIR)))
BRIDGE_STATE_FILE = STATE_DIR / "bridge-state.json"
OWNERSHIP_FILE = STATE_DIR / "owned-tabs.json"
LEASES_FILE = STATE_DIR / "target-leases.json"
# Per-session: agent's view of the page (sticky tab + element refs + events).
BINDINGS_FILE = SESSION_DIR / "bindings.json"
REFS_FILE = SESSION_DIR / "observe-refs.json"
EVENTS_FILE = SESSION_DIR / "events.json"
MAX_OWNED_TABS = int(os.environ.get("AGENT_BROWSER_MAX_OWNED_TABS", "8"))
AB_PRIMARY_LEASE_TTL = float(os.environ.get("AB_PRIMARY_LEASE_TTL", "86400"))
AB_SECONDARY_LEASE_TTL = float(os.environ.get("AB_SECONDARY_LEASE_TTL", "1800"))
AB_SESSION_LEASE_TTL = AB_PRIMARY_LEASE_TTL
CDP_HTTP_PID_FILE = STATE_DIR / "cdp-http.pid"
CDP_HTTP_SCRIPT = STATE_DIR / "cdp-http-shim.cjs"
CDP_SESSION_PORT = int(os.environ.get("AGENT_BROWSER_CDP_SESSION_PORT", "19223"))
CDP_SESSION_PID_FILE = STATE_DIR / "cdp-session.pid"
CDP_SESSION_SCRIPT = STATE_DIR / "cdp-session.cjs"
REVERSE_CONTEXT_DIR = Path(
    os.environ.get(
        "REVERSE_CONTEXT_DIR",
        os.environ.get("AGENT_BROWSER_REVERSE_CONTEXT_DIR", str(HOME / ".local/share/reverse-context")),
    )
)
LIVE_PORT = int(os.environ.get("AGENT_BROWSER_LIVE_PORT", "28765"))
USER_CHROME_PROFILE = os.environ.get("AGENT_BROWSER_USER_CHROME_PROFILE", "Default")
if IS_DARWIN:
    _default_user_cookies = (
        HOME / "Library/Application Support/Google/Chrome" / USER_CHROME_PROFILE / "Cookies"
    )
else:
    _default_user_cookies = (
        WINDOWS_HOME / "AppData/Local/Google/Chrome/User Data" / USER_CHROME_PROFILE / "Network/Cookies"
    )
USER_CHROME_COOKIES = Path(os.environ.get("AGENT_BROWSER_USER_CHROME_COOKIES", str(_default_user_cookies)))
