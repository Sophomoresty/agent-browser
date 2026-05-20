from __future__ import annotations

import time
import urllib.request
import base64
from urllib.parse import unquote_to_bytes
from pathlib import Path
from typing import Any

from . import cdp
from .config import ARTIFACT_DIR, BRIDGE_PORT


def wait_stable(path: Path, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    last = -1
    stable = 0
    while time.time() < deadline:
        if path.exists():
            size = path.stat().st_size
            if size > 0 and size == last:
                stable += 1
                if stable >= 2:
                    return True
            else:
                stable = 0
            last = size
        time.sleep(0.5)
    return path.exists() and path.stat().st_size > 0


def direct_download(url: str, output: Path) -> dict[str, Any]:
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        if url.startswith("data:"):
            header, _, payload = url.partition(",")
            raw = base64.b64decode(payload) if ";base64" in header else unquote_to_bytes(payload)
            output.write_bytes(raw)
            return {"ok": True, "path": str(output), "size": output.stat().st_size, "method": "direct-data-url"}
        req = urllib.request.Request(url, headers={"User-Agent": "agent-browser-cli/0.4"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            output.write_bytes(resp.read())
        return {"ok": True, "path": str(output), "size": output.stat().st_size, "method": "direct"}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "path": str(output)}


def browser_download(url: str, output: Path, *, port: int = BRIDGE_PORT, timeout: float = 60.0) -> dict[str, Any]:
    if url.startswith("data:"):
        return direct_download(url, output)
    info = cdp.version(port)
    if not info or not info.get("webSocketDebuggerUrl"):
        return direct_download(url, output)
    output.parent.mkdir(parents=True, exist_ok=True)
    res = cdp.node_cdp_call(info["webSocketDebuggerUrl"], "Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(output.parent)}, timeout=10)
    if not res.get("ok"):
        return {"ok": False, "error": "set download behavior failed", "details": res}
    cdp.node_cdp_call(info["webSocketDebuggerUrl"], "Target.createTarget", {"url": url}, timeout=10)
    ok = wait_stable(output, timeout=timeout)
    if ok:
        return {"ok": True, "path": str(output), "size": output.stat().st_size, "method": "cdp"}
    candidates = sorted(output.parent.glob("*"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for candidate in candidates[:5]:
        if candidate.is_file() and not candidate.name.endswith(".crdownload") and wait_stable(candidate, timeout=2):
            if candidate != output and not output.exists():
                candidate.rename(output)
            return {"ok": True, "path": str(output), "size": output.stat().st_size, "method": "cdp", "landed_as": candidate.name}
    return {"ok": False, "error": "download_not_landed", "expected_path": str(output)}


def default_output(filename: str | None = None) -> Path:
    name = filename or f"download-{int(time.time())}"
    return ARTIFACT_DIR / "downloads" / name
