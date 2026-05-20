from __future__ import annotations

import os
from pathlib import Path

TOOL_NAME = "agent-browser-cli"
HOME = Path.home()
STATE_DIR = Path(os.environ.get("AGENT_BROWSER_STATE_DIR", str(HOME / ".local/share/agent-browser-cli")))
ARTIFACT_DIR = Path(os.environ.get("AGENT_BROWSER_ARTIFACT_DIR", str(HOME / ".local/share/codex-cli-artifacts/agent-browser")))
BRIDGE_PORT = int(os.environ.get("AGENT_BROWSER_BRIDGE_PORT", "19222"))
CHROME_PORT = int(os.environ.get("AGENT_BROWSER_CHROME_PORT", "19221"))
WINDOWS_USER = os.environ.get("AGENT_BROWSER_WINDOWS_USER", "Sophomores")
WINDOWS_HOME = Path(os.environ.get("AGENT_BROWSER_WINDOWS_HOME", f"/mnt/c/Users/{WINDOWS_USER}"))
CHROME_BINARY_ROOT = Path(os.environ.get("AGENT_BROWSER_CHROME_BINARY_ROOT", str(WINDOWS_HOME / "AppData/Local/agent-browser-cli/chrome-for-testing")))
CHROME_PROFILE = Path(os.environ.get("AGENT_BROWSER_CHROME_PROFILE", str(WINDOWS_HOME / "AppData/Local/CodexChrome")))
EXTENSION_DIR = Path(os.environ.get("AGENT_BROWSER_EXTENSION_DIR", str(STATE_DIR / "managed-extension")))
BRIDGE_STATE_FILE = STATE_DIR / "bridge-state.json"
OWNERSHIP_FILE = STATE_DIR / "owned-tabs.json"
BINDINGS_FILE = STATE_DIR / "bindings.json"
CDP_HTTP_PID_FILE = STATE_DIR / "cdp-http.pid"
CDP_HTTP_SCRIPT = STATE_DIR / "cdp-http-shim.cjs"
USER_CHROME_PROFILE = os.environ.get("AGENT_BROWSER_USER_CHROME_PROFILE", "Default")
USER_CHROME_COOKIES = Path(os.environ.get("AGENT_BROWSER_USER_CHROME_COOKIES", str(WINDOWS_HOME / "AppData/Local/Google/Chrome/User Data" / USER_CHROME_PROFILE / "Network/Cookies")))
PYTHON = Path(os.environ.get("AGENT_BROWSER_PYTHON", str(HOME / ".local/opt/agent-browser-mcp-venv/bin/python")))
