"""Keep unit tests off the real agent-browser state.

Every state path is redirected into a temp dir at import time, before any
agent_browser module reads its config.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_ROOT = tempfile.mkdtemp(prefix="ab-tests-")
atexit.register(shutil.rmtree, _ROOT, ignore_errors=True)

_DIRS = {
    "AGENT_BROWSER_STATE_DIR": "state",
    "AGENT_BROWSER_ARTIFACT_DIR": "artifacts",
    "AGENT_BROWSER_REVERSE_CONTEXT_DIR": "reverse-context",
    "AB_NETWORK_BODY_DIR": "network_bodies",
}
for _key, _sub in _DIRS.items():
    os.environ[_key] = os.path.join(_ROOT, _sub)
os.environ["AB_PROXY_FILE"] = os.path.join(_ROOT, "proxies.txt")
os.environ["AB_PROXY_STATE"] = os.path.join(_ROOT, "proxy_state.json")
