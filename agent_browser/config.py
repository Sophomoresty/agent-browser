from __future__ import annotations

import os
from pathlib import Path

TOOL_NAME = "agent-browser-cli"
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
BINDINGS_FILE = STATE_DIR / "bindings.json"
REFS_FILE = STATE_DIR / "observe-refs.json"
EVENTS_FILE = STATE_DIR / "events.json"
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
