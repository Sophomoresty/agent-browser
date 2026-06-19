"""Daemon client — connects to ab-accel daemon for fast operations.

Architecture (inspired by vercel-agent):
- ab-accel daemon listens on Unix socket
- CLI sends newline-delimited JSON commands
- Daemon responds with JSON
- Falls back to subprocess if daemon not running
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

_SOCKET_PATH = Path(os.environ.get("AB_ACCEL_SOCKET", os.path.expanduser("~/.local/share/agent-browser/ab-accel.sock")))
_DAEMON_TIMEOUT = 5.0


class AccelClient:
    """Client for ab-accel daemon (Unix socket IPC)."""

    def __init__(self):
        self._sock: socket.socket | None = None
        self._connected = False

    def is_available(self) -> bool:
        return shutil.which("ab-accel") is not None

    def daemon_alive(self) -> bool:
        result = self._call_daemon("ping", {})
        return result is not None and result.get("ok", False)

    def ensure_daemon(self) -> bool:
        if self.daemon_alive():
            return True
        if not self.is_available():
            return False
        # Keep the daemon's CDP pool pointed at the same Chrome port ab uses.
        env = dict(os.environ)
        chrome_port = os.environ.get("AGENT_BROWSER_CHROME_PORT")
        if chrome_port and not env.get("AB_CHROME_PORT"):
            env["AB_CHROME_PORT"] = chrome_port
        subprocess.Popen(
            ["ab-accel", "daemon"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
        import time

        for _ in range(20):
            time.sleep(0.1)
            if self.daemon_alive():
                return True
        return False

    def dom_simplify(self, html: str) -> dict[str, Any]:
        return self._call("dom-simplify", {"html": html, "mode": "simplified"})

    def annotate(self, image_path: str, refs: list[dict]) -> dict[str, Any]:
        return self._call("annotate", {"image_path": image_path, "refs": refs})

    def json_extract(self, data: Any, path: str) -> dict[str, Any]:
        return self._call("json-extract", {"data": data, "path": path})

    def cdp_command(self, target_id: str, method: str, params: dict | None = None) -> dict[str, Any]:
        result = self._call_daemon("cdp", {"target_id": target_id, "method": method, "params": params or {}})
        if result is not None:
            return result
        return {"ok": False, "error": "daemon not available for CDP"}

    def evaluate(self, target_id: str, expression: str, *, await_promise: bool = True) -> dict[str, Any]:
        result = self._call_daemon(
            "evaluate", {"target_id": target_id, "expression": expression, "await_promise": await_promise}
        )
        if result is not None:
            return result
        return {"ok": False, "error": "daemon not available for evaluate"}

    def snapshot(self, target_id: str) -> dict[str, Any]:
        result = self._call_daemon("snapshot", {"target_id": target_id})
        if result is not None:
            return result
        return {"ok": False, "error": "daemon not available for snapshot"}

    def navigate(self, target_id: str, url: str) -> dict[str, Any]:
        result = self._call_daemon("navigate", {"target_id": target_id, "url": url})
        if result is not None:
            return result
        return {"ok": False, "error": "daemon not available for navigate"}

    def _call(self, command: str, payload: dict) -> dict[str, Any]:
        # Try daemon first
        result = self._call_daemon(command, payload)
        if result is not None:
            return result
        # Fallback to subprocess
        return self._call_subprocess(command, payload)

    def _call_daemon(self, command: str, payload: dict) -> dict[str, Any] | None:
        if not _SOCKET_PATH.exists():
            return None
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(_DAEMON_TIMEOUT)
            sock.connect(str(_SOCKET_PATH))
            msg = json.dumps({"command": command, **payload}) + "\n"
            sock.sendall(msg.encode())
            response = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                response += chunk
                if b"\n" in response:
                    break
            sock.close()
            return json.loads(response.decode().strip())
        except ConnectionRefusedError:
            # Stale socket file (daemon died, file lingered). Unlink so future
            # calls in this process skip the daemon path immediately instead of
            # paying the connect timeout each time.
            try:
                _SOCKET_PATH.unlink()
            except OSError:
                pass
            return None
        except (OSError, json.JSONDecodeError, TimeoutError):
            return None

    def _call_subprocess(self, command: str, payload: dict) -> dict[str, Any]:
        if not self.is_available():
            return {"ok": False, "error": "ab-accel not in PATH"}
        try:
            input_data = json.dumps(payload)
            result = subprocess.run(["ab-accel", command], input=input_data, capture_output=True, text=True, timeout=15)
            if result.returncode == 0:
                return json.loads(result.stdout)
            return {"ok": False, "error": result.stderr.strip() or "ab-accel failed"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "ab-accel timeout"}
        except (json.JSONDecodeError, FileNotFoundError) as e:
            return {"ok": False, "error": str(e)}


_client: AccelClient | None = None


def get_accel() -> AccelClient:
    global _client
    if _client is None:
        _client = AccelClient()
    return _client
