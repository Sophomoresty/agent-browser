from __future__ import annotations

import json
import subprocess
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from .context_store import ContextError
from .node_runtime import node_env
from .transport import Connection as Connection
from .transport import open_page


@contextmanager
def page_connection(port: int, target_id: str):
    if not target_id or not any(t.get("id") == target_id and t.get("type") == "page" for t in tabs(port)):
        raise ContextError("tab_not_found")
    client = open_page(port, target_id)
    try:
        yield client
    finally:
        client.close()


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
    """Create exactly one target. Never open a foreground tab after an uncertain reply."""
    from agent_browser.browser_context import browser

    try:
        with browser(port) as client:
            target_id = client.call(
                "Target.createTarget", url=url, background=bool(background), focus=False, _timeout=8
            ).get("targetId")
    except ContextError as exc:
        return {"ok": False, "error": exc.code}
    if not isinstance(target_id, str) or not target_id:
        return {"ok": False, "error": "target_creation_unconfirmed"}
    tab = next((t for t in tabs(port) if t["id"] == target_id), None)
    return {"ok": True, "tab": tab or {"id": target_id, "url": url, "type": "page", "title": ""}}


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
    # The pool is keyed by (port, target), including registered named instances.
    from agent_browser.transport import ws_cdp_call

    result = ws_cdp_call(target_id, method, params, chrome_port=port, timeout=timeout)
    if result.get("ok") or result.get("response"):
        return result
    targets = tab_snapshot(port)
    if targets is not None and not any(t.get("id") == target_id for t in targets):
        return {"ok": False, "error": "tab_not_found", "targetId": target_id, "outcome": "unknown"}
    return {**result, "outcome": "unknown"}


def dispatch_input(
    port: int, target_id: str, prepare: str, method: str, events: Callable[[dict], list[dict]]
) -> dict[str, Any]:
    """Measure the element after focusing the renderer. No OS activation or input replay."""
    attempted = False
    stage = "focus"
    try:
        # Focus emulation is socket-scoped. Closing this one connection resets
        # it without disturbing another client, even on partial input failure.
        with page_connection(port, target_id) as client:
            client.call("Emulation.setFocusEmulationEnabled", enabled=True, _timeout=8)
            stage = "prepare"
            response = client.call(
                "Runtime.evaluate", expression=prepare, returnByValue=True, awaitPromise=True, _timeout=8
            )
            value = response.get("result", {}).get("value")
            if not isinstance(value, dict) or "exceptionDetails" in response:
                return {"ok": False, "error": "input_prepare_failed"}
            if not value.get("ok"):
                return value
            for event in events(value):
                stage = event["type"]
                if stage != "mouseMoved":
                    attempted = True
                client.call(method, _timeout=8, **event)
            return value
    except ContextError as exc:
        return {
            "ok": False,
            "error": "input_unconfirmed" if attempted else exc.code,
            "event": stage,
            "dispatchAttempted": attempted,
            "detail": exc.code,
        }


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
