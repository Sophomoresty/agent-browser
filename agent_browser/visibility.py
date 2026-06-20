from __future__ import annotations

from typing import Any

from . import cdp


def _browser_ws(port: int) -> str | None:
    """Return the browser-level CDP WebSocket URL, falling back to a page target.

    `Browser.*` commands work on the browser endpoint exposed under
    /json/version. If that endpoint is missing (older shim) we fall back to a
    page target -- `Browser.getWindowForTarget` works there too because the
    target ID is implicit on the connection."""
    info = cdp.version(port)
    if info and info.get("webSocketDebuggerUrl"):
        return str(info["webSocketDebuggerUrl"])
    pages = [t for t in cdp.tabs(port) if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    return str(pages[0]["webSocketDebuggerUrl"]) if pages else None


def _cdp(ws: str, method: str, params: dict[str, Any] | None = None, *, timeout: float = 5.0) -> dict[str, Any]:
    return cdp.node_cdp_call(ws, method, params or {}, timeout=timeout)


def chrome_visibility_state(*, port: int, visible: bool) -> dict[str, Any]:
    """Show or hide the managed Chrome window via CDP `Browser.setWindowBounds`.

    Two-step protocol (verified stable):
      1. setWindowBounds {windowState:"normal"} -- minimized -> normal.
         Required first because while minimized, geometry changes are ignored.
      2. setWindowBounds {bounds:{left,top,width,height}} -- move on-screen.

    For hide we set windowState=minimized directly (no -32000 off-screen
    fakery). This works regardless of the window starting state, including
    Chrome's headed launch quirk that places the window at (-32000,-32000)
    minimized which Win32 ShowWindow/MoveWindow cannot recover from."""

    ws = _browser_ws(port)
    if not ws:
        return {"ok": False, "visible": None, "error": "managed Chrome bridge not reachable", "transport": "cdp"}

    pages = [t for t in cdp.tabs(port) if t.get("type") == "page"]
    if not pages:
        return {"ok": False, "visible": None, "error": "no page target found; Chrome has no tabs yet", "transport": "cdp"}
    target_id = str(pages[0].get("id") or "")

    win_resp = _cdp(ws, "Browser.getWindowForTarget", {"targetId": target_id} if target_id else None)
    if not win_resp.get("ok"):
        return {"ok": False, "visible": None, "error": f"getWindowForTarget failed: {win_resp.get('error') or win_resp}", "transport": "cdp"}
    response = win_resp.get("response") or {}
    result = response.get("result") if isinstance(response, dict) else None
    window_id = (result or {}).get("windowId")
    if window_id is None:
        return {"ok": False, "visible": None, "error": "windowId missing from getWindowForTarget", "transport": "cdp", "raw": win_resp}

    if not visible:
        hide = _cdp(ws, "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "minimized"}})
        ok = bool(hide.get("ok"))
        bounds_resp = _cdp(ws, "Browser.getWindowBounds", {"windowId": window_id})
        bounds = ((bounds_resp.get("response") or {}).get("result") or {}).get("bounds") if bounds_resp.get("ok") else None
        return {
            "ok": ok,
            "visible": False,
            "windowId": window_id,
            "bounds": bounds,
            "verified": bool(bounds and bounds.get("windowState") == "minimized"),
            "transport": "cdp",
            "error": None if ok else f"minimize failed: {hide.get('error') or hide}",
        }

    step1 = _cdp(ws, "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}})
    if not step1.get("ok"):
        return {"ok": False, "visible": None, "error": f"restore failed: {step1.get('error') or step1}", "transport": "cdp", "windowId": window_id}
    step2 = _cdp(ws, "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"left": 200, "top": 100, "width": 1400, "height": 900}})
    ok = bool(step2.get("ok"))
    bounds_resp = _cdp(ws, "Browser.getWindowBounds", {"windowId": window_id})
    bounds = ((bounds_resp.get("response") or {}).get("result") or {}).get("bounds") if bounds_resp.get("ok") else None
    return {
        "ok": ok,
        "visible": True,
        "windowId": window_id,
        "bounds": bounds,
        "verified": bool(bounds and bounds.get("windowState") == "normal"),
        "transport": "cdp",
        "error": None if ok else f"setWindowBounds failed: {step2.get('error') or step2}",
    }
