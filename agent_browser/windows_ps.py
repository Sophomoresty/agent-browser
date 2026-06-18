from __future__ import annotations

import json
import subprocess
from typing import Any


def run_pwsh(command: str, timeout: float = 20.0) -> dict[str, Any]:
    cmd = ["win-tool", "pwsh", "--", "-NoLogo", "-NoProfile", "-Command", command]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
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
