from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
from typing import Any

from .node_runtime import node_env

_ACCEL_BYPASS_METHOD_PREFIXES = (
    "Input.",
)
_ACCEL_BYPASS_METHODS = {
    "Page.bringToFront",
}


def http_json(port: int, path: str, timeout: float = 3.0) -> Any:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def version(port: int) -> dict[str, Any] | None:
    try:
        return http_json(port, "/json/version")
    except Exception:
        return None


def tabs(port: int) -> list[dict[str, Any]]:
    try:
        data = http_json(port, "/json/list")
        return data if isinstance(data, list) else []
    except Exception:
        return []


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
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/json/close/{target_id}"), timeout=3)
        return True
    except Exception:
        return False


def tab_cdp_call(
    port: int, target_id: str, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0
) -> dict[str, Any]:
    # Fast path: route through the ab-accel daemon's pooled, persistent CDP
    # WebSocket (no per-call node spawn). Falls back to node subprocess when the
    # daemon is unavailable or errors, preserving the legacy response shape.
    # Skip accel when targeting a non-default port (e.g. external Chrome via tunnel).
    from agent_browser.config import BRIDGE_PORT
    if port == BRIDGE_PORT or port == BRIDGE_PORT - 1:
        accel = _accel_cdp_call(target_id, method, params or {})
        if accel is not None:
            return accel
    tab = next((t for t in tabs(port) if t.get("id") == target_id), None)
    if not tab or not tab.get("webSocketDebuggerUrl"):
        return {"ok": False, "error": "tab_not_found", "targetId": target_id}
    return node_cdp_call(tab["webSocketDebuggerUrl"], method, params or {}, timeout=timeout)


def _accel_cdp_call(target_id: str, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """Try the ab-accel daemon. Returns a node-compatible {ok, response:{result}}
    envelope on success, or None to signal the caller to fall back to node."""
    if not target_id or os.environ.get("AB_DISABLE_ACCEL_CDP"):
        return None
    if method in _ACCEL_BYPASS_METHODS or any(method.startswith(prefix) for prefix in _ACCEL_BYPASS_METHOD_PREFIXES):
        return None
    try:
        from agent_browser.accel_client import get_accel
    except Exception:
        return None
    client = get_accel()
    if not _SOCKET_PATH_EXISTS():
        return None
    res = client.cdp_command(target_id, method, params)
    if not isinstance(res, dict) or not res.get("ok"):
        # daemon down / target not in pool / CDP error -> fall back to node
        return None
    # Normalize daemon's {ok, result} to the legacy {ok, response: {result}} shape.
    return {"ok": True, "response": {"result": res.get("result")}}


def _SOCKET_PATH_EXISTS() -> bool:
    sock = os.environ.get("AB_ACCEL_SOCKET") or os.path.expanduser("~/.local/share/agent-browser/ab-accel.sock")
    return os.path.exists(sock)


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
    error_text = response.get("errorText") if isinstance(response, dict) else None
    if error_text:
        return {"ok": False, "error": str(error_text), "targetId": target_id, "url": url}
    return {"ok": bool(result.get("ok")), "targetId": target_id, "url": url, "response": response}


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
