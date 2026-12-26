from __future__ import annotations

import json
import subprocess
import time
import urllib.parse
import urllib.request
from typing import Any

from .node_runtime import node_env

_POOL_BYPASS_METHOD_PREFIXES = (
    "Input.",
)
_POOL_BYPASS_METHODS = {
    "Page.bringToFront",
}
# Methods above bypass the persistent connection pool to avoid focus/input races.


def http_json(port: int, path: str, timeout: float = 3.0) -> Any:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def version(port: int) -> dict[str, Any] | None:
    try:
        return http_json(port, "/json/version")
    except Exception:
        return None


def tab_snapshot(port: int, timeout: float = 3.0) -> list[dict[str, Any]] | None:
    """Keep a confirmed empty target list distinct from a failed or malformed response."""
    try:
        rows = http_json(port, "/json/list", timeout=timeout)
    except Exception:
        return None
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] for row in rows
    ):
        return None
    return rows


def tabs(port: int) -> list[dict[str, Any]]:
    return tab_snapshot(port) or []


def new_tab(port: int, url: str = "about:blank", *, background: bool = True) -> dict[str, Any]:
    """Open a new tab. Defaults to `background=true` (does NOT raise the
    Chrome window) to avoid stealing focus when several conversations open
    pages concurrently. Falls back to the legacy /json/new endpoint when the
    browser-level WS is not reachable."""
    info = version(port)
    browser_ws = info.get("webSocketDebuggerUrl") if info else None
    if browser_ws:
        resp = node_cdp_call(
            browser_ws,
            "Target.createTarget",
            {"url": url, "background": bool(background)},
            timeout=8.0,
        )
        if resp.get("ok"):
            target_id = ((resp.get("response") or {}).get("result") or {}).get("targetId")
            if target_id:
                # Resolve the new target back to the /json/list shape so callers
                # keep getting webSocketDebuggerUrl, type, title, url.
                for tab in tabs(port):
                    if tab.get("id") == target_id:
                        return {"ok": True, "tab": tab}
                return {"ok": True, "tab": {"id": target_id, "url": url, "type": "page", "title": ""}}
    quoted = urllib.parse.quote(url, safe="")
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{quoted}", method="PUT")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
            return {"ok": True, "tab": data, "fallback": "json_new"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def close_tab(port: int, target_id: str) -> bool:
    """Chrome acknowledges close asynchronously. Only a fresh list proves absence."""
    if not target_id:
        return False
    quoted = urllib.parse.quote(target_id, safe="")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/close/{quoted}", timeout=3):
            pass
    except OSError:
        # A missing target or a lost acknowledgement can still mean the tab is gone.
        pass
    for delay in (0, 0.05, 0.1, 0.2):
        if delay:
            time.sleep(delay)
        rows = tab_snapshot(port, timeout=1.0)
        if rows is None:
            return False
        if all(tab["id"] != target_id for tab in rows):
            return True
    return False


def tab_cdp_call(
    port: int, target_id: str, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0
) -> dict[str, Any]:
    # Fast path: use python websockets persistent connection pool (no per-call node spawn).
    # Falls back to node subprocess on connection errors or non-default ports.
    from agent_browser.config import BRIDGE_PORT
    from agent_browser.transport import ws_cdp_call

    if port == BRIDGE_PORT or port == BRIDGE_PORT - 1:
        # Input.* methods need page focus, bringToFront can race with pool reconnect
        bypass_pool = method in _POOL_BYPASS_METHODS or any(
            method.startswith(prefix) for prefix in _POOL_BYPASS_METHOD_PREFIXES
        )
        if not bypass_pool:
            result = ws_cdp_call(target_id, method, params, chrome_port=port, timeout=timeout)
            if result.get("ok"):
                return result
            # transport error (target not found / connection closed) -> fallback

    tab = next((t for t in tabs(port) if t.get("id") == target_id), None)
    if not tab or not tab.get("webSocketDebuggerUrl"):
        return {"ok": False, "error": "tab_not_found", "targetId": target_id}
    return node_cdp_call(tab["webSocketDebuggerUrl"], method, params or {}, timeout=timeout)


def eval_tab(
    port: int, target_id: str, expression: str, *, timeout: float = 10.0, await_promise: bool = True
) -> dict[str, Any]:
    return tab_cdp_call(
        port,
        target_id,
        "Runtime.evaluate",
        {"expression": expression, "awaitPromise": await_promise, "returnByValue": True},
        timeout=timeout,
    )


def navigate_tab(port: int, target_id: str, url: str, *, timeout: float = 15.0) -> dict[str, Any]:
    result = tab_cdp_call(port, target_id, "Page.navigate", {"url": url}, timeout=timeout)
    response = result.get("response", {}).get("result", {}) if result.get("ok") else {}
    if not isinstance(response, dict) or response.get("isDownload"):
        return {"ok": False, "error": "not_a_document_navigation", "targetId": target_id}
    if not result.get("ok") or result.get("response", {}).get("error"):
        return {"ok": False, "error": "navigation_failed", "targetId": target_id}
    error_text = response.get("errorText")
    if error_text:
        return {"ok": False, "error": str(error_text), "targetId": target_id, "url": url}
    loader = response.get("loaderId")
    if loader:
        deadline = time.monotonic() + min(timeout, 5.0)
        while time.monotonic() < deadline:
            tree = tab_cdp_call(port, target_id, "Page.getFrameTree", {}, timeout=2.0)
            frame = tree.get("response", {}).get("result", {}).get("frameTree", {}).get("frame", {})
            if tree.get("ok") and frame.get("loaderId") == loader:
                break
            time.sleep(0.1)
        else:
            return {"ok": False, "error": "document_not_committed", "targetId": target_id}
    return {"ok": True, "targetId": target_id, "url": url, "response": response}


def node_cdp_call(
    ws_url: str, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0
) -> dict[str, Any]:
    script = f"""
const WebSocket = require('ws');
const ws = new WebSocket({json.dumps(ws_url)});
const msg = JSON.stringify({{id:1, method:{json.dumps(method)}, params:{json.dumps(params or {})}}});
let done = false;
ws.on('open', () => ws.send(msg));
ws.on('message', (data) => {{ const parsed = JSON.parse(data); if (parsed.id === 1) {{ done = true; console.log(JSON.stringify(parsed)); ws.close(); setTimeout(() => process.exit(0), 20); }} }});
ws.on('error', (e) => {{ console.log(JSON.stringify({{error:String(e)}})); process.exit(1); }});
setTimeout(() => {{ if (!done) {{ console.log(JSON.stringify({{error:'timeout'}})); process.exit(1); }} }}, {int(timeout * 1000)});
"""
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout + 5,
        env=node_env(),
    )
    if proc.returncode != 0:
        return {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip(), "returncode": proc.returncode}
    try:
        data = json.loads(proc.stdout.strip())
    except Exception as exc:
        return {"ok": False, "error": f"non-json cdp response: {exc}", "stdout": proc.stdout.strip()}
    return {"ok": "error" not in data, "response": data}


def wait_version(port: int, timeout: float = 10.0) -> dict[str, Any] | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = version(port)
        if info:
            return info
        time.sleep(0.3)
    return None
