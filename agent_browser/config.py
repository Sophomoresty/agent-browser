from __future__ import annotations

import os
import re
from pathlib import Path

TOOL_NAME = "agent-browser-cli"
HOME = Path.home()

# Single source of truth for session-id validation, shared with _entry.py.
# Restricting to this charset is what keeps SESSION_DIR inside STATE_DIR (no
# path traversal via "..", "/", etc.).
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def sanitize_session_id(value: str | None) -> str:
    """Return a safe session id, falling back to 'default' for missing or
    malformed input. This is the trust boundary for the per-session path: it
    runs here (where SESSION_DIR is built) so direct imports of this module
    cannot be tricked into escaping STATE_DIR, regardless of entry point."""
    raw = (value or "").strip()
    return raw if SESSION_ID_RE.match(raw) else "default"


def _infer_windows_home() -> Path:
    explicit = os.environ.get("AGENT_BROWSER_WINDOWS_HOME")
    if explicit:
        return Path(explicit)
    users_root = Path("/mnt/c/Users")
    preferred = [
        os.environ.get("AGENT_BROWSER_WINDOWS_USER"),
        os.environ.get("USERNAME"),
        os.environ.get("USER"),
        HOME.name,
    ]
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
SESSION_ID = sanitize_session_id(os.environ.get("AB_SESSION_ID"))
SESSION_DIR = STATE_DIR / "sessions" / SESSION_ID
ARTIFACT_DIR = Path(
    os.environ.get("AGENT_BROWSER_ARTIFACT_DIR", str(HOME / ".local/share/codex-cli-artifacts/agent-browser"))
)
BRIDGE_PORT = int(os.environ.get("AGENT_BROWSER_BRIDGE_PORT", "19222"))
CHROME_PORT = int(os.environ.get("AGENT_BROWSER_CHROME_PORT", "19221"))
WINDOWS_HOME = _infer_windows_home()
WINDOWS_USER = WINDOWS_HOME.name
CHROME_BINARY_ROOT = Path(
    os.environ.get(
        "AGENT_BROWSER_CHROME_BINARY_ROOT", str(WINDOWS_HOME / "AppData/Local/agent-browser-cli/chrome-for-testing")
    )
)
CHROME_PROFILE = Path(os.environ.get("AGENT_BROWSER_CHROME_PROFILE", str(WINDOWS_HOME / "AppData/Local/CodexChrome")))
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
USER_CHROME_COOKIES = Path(
    os.environ.get(
        "AGENT_BROWSER_USER_CHROME_COOKIES",
        str(WINDOWS_HOME / "AppData/Local/Google/Chrome/User Data" / USER_CHROME_PROFILE / "Network/Cookies"),
    )
)
