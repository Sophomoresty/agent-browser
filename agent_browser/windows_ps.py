from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def _host_json_path() -> Path | None:
    user = os.environ.get("WIN_USER") or os.environ.get("USER") or Path.home().name
    path = Path("/mnt/c/Users") / user / "AppData/Local/win-exec-host/host.json"
    return path if path.exists() else None


def _run_via_host(command: str, timeout: float) -> dict[str, Any]:
    host_path = _host_json_path()
    if not host_path:
        return {"ok": False, "error": "win-exec-host host.json not found"}
    try:
        host = json.loads(host_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"failed to read host.json: {exc}"}
    port = host.get("port")
    token = host.get("token")
    if not port or not token:
        return {"ok": False, "error": "win-exec-host host.json missing port/token"}

    url = f"http://127.0.0.1:{port}/exec"
    body = json.dumps(
        {
            "shell": "pwsh",
            "command": command,
            "timeout": timeout,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "X-Token": str(token)},
        method="POST",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout + 5) as resp:
            payload = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read() or b"{}")
        except Exception:
            payload = {
                "ok": False,
                "error": f"host HTTP {exc.code}",
                "returncode": exc.code,
                "stdout": "",
                "stderr": "",
            }
    except Exception as exc:
        return {"ok": False, "error": f"win-exec-host unreachable: {exc}"}

    payload.setdefault("returncode", 1)
    payload.setdefault("stdout", "")
    payload.setdefault("stderr", "")
    payload.setdefault("timed_out", False)
    payload.setdefault("timeout_sec", timeout)
    payload.setdefault("elapsed_sec", round(time.monotonic() - started, 3))
    return payload


def run_pwsh(command: str, timeout: float = 20.0) -> dict[str, Any]:
    result = _run_via_host(command, timeout)
    if result.get("ok") is True:
        return result

    cmd = ["win-tool", "pwsh", "--", "-NoLogo", "-NoProfile", "-Command", command]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        if result.get("error"):
            return result
        return {"ok": False, "error": str(exc)}
    try:
        wrapper = json.loads(proc.stdout)
    except Exception:
        wrapper = {
            "ok": proc.returncode == 0,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "returncode": proc.returncode,
        }
    wrapper.setdefault("returncode", proc.returncode)
    wrapper.setdefault("stdout", proc.stdout)
    wrapper.setdefault("stderr", proc.stderr)
    return wrapper
