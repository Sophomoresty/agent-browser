from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import Any

from . import cdp
from .config import IS_DARWIN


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


def chrome_visibility_state(
    *, port: int, visible: bool, on_created: Callable[[str], None] | None = None
) -> dict[str, Any]:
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

    snapshot = cdp.tab_snapshot(port)
    if snapshot is None:
        return {"ok": False, "error": "tab_list_unavailable"}
    pages = [t for t in snapshot if t.get("type") == "page"]
    pid = None
    if IS_DARWIN:
        from .darwin_chrome import set_app_foreground
        from .instances import _port_process

        pid, _ = _port_process(port)
        if not pid:
            return {"ok": False, "error": "window_owner_unavailable", "port": port}
        if not pages and not visible:
            # Hiding a windowless app requires no window or temporary page.
            try:
                result = set_app_foreground(False, pid=pid)
            except (OSError, subprocess.SubprocessError) as exc:
                return {"ok": False, "error": type(exc).__name__}
            return {**result, "verified": bool(result.get("ok") and result.get("hidden"))}
        if not pages:
            created = cdp.new_tab(port)
            if not created.get("ok"):
                return created
            pages = [created["tab"]]
            if on_created:
                # Publish before any slow window RPC. An interrupted caller can
                # leave this target behind even when the window never appeared.
                on_created(pages[0]["id"])
    if not pages:
        return {
            "ok": False,
            "visible": None,
            "error": "no page target found; Chrome has no tabs yet",
            "transport": "cdp",
        }
    try:
        return _set_window_bounds(ws, pages, visible, pid)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": type(exc).__name__}


def _set_window_bounds(ws: str, pages: list[dict], visible: bool, pid: int | None) -> dict[str, Any]:
    target_id = str(pages[0].get("id") or "")

    win_resp = _cdp(ws, "Browser.getWindowForTarget", {"targetId": target_id} if target_id else None)
    if not win_resp.get("ok"):
        return {
            "ok": False,
            "visible": None,
            "error": f"getWindowForTarget failed: {win_resp.get('error') or win_resp}",
            "transport": "cdp",
        }
    response = win_resp.get("response") or {}
    result = response.get("result") if isinstance(response, dict) else None
    window_id = (result or {}).get("windowId")
    if window_id is None:
        return {
            "ok": False,
            "visible": None,
            "error": "windowId missing from getWindowForTarget",
            "transport": "cdp",
            "raw": win_resp,
        }

    def _darwin_foreground(show: bool) -> dict[str, Any] | None:
        if not IS_DARWIN:
            return None
        from .darwin_chrome import set_app_foreground

        return set_app_foreground(show, pid=pid)

    if not visible:
        darwin = _darwin_foreground(False)
        hide = _cdp(ws, "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "minimized"}})
        ok = bool(darwin.get("ok") if darwin else hide.get("ok"))
        # Keep focus emulation on so pages still run while the app is hidden.
        for page in pages:
            page_ws = page.get("webSocketDebuggerUrl")
            if page_ws:
                _cdp(str(page_ws), "Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=2.0)
        bounds_resp = _cdp(ws, "Browser.getWindowBounds", {"windowId": window_id})
        bounds = (
            ((bounds_resp.get("response") or {}).get("result") or {}).get("bounds") if bounds_resp.get("ok") else None
        )
        return {
            "ok": ok,
            "visible": False,
            "windowId": window_id,
            "bounds": bounds,
            "verified": bool((darwin or {}).get("hidden") or (bounds and bounds.get("windowState") == "minimized")),
            "transport": (darwin or {}).get("transport") or "cdp",
            "darwin": darwin,
            "error": None if ok else f"hide failed: {(darwin or {}).get('error') or hide.get('error') or hide}",
        }

    step1 = _cdp(ws, "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}})
    if not step1.get("ok"):
        return {
            "ok": False,
            "visible": None,
            "error": f"restore failed: {step1.get('error') or step1}",
            "transport": "cdp",
            "windowId": window_id,
        }
    step2 = _cdp(
        ws,
        "Browser.setWindowBounds",
        {"windowId": window_id, "bounds": {"left": 200, "top": 100, "width": 1400, "height": 900}},
    )
    ok = bool(step2.get("ok"))
    darwin = _darwin_foreground(True)
    if darwin:
        ok = bool(ok and darwin.get("ok"))

    # Fix visibility: Chrome launched offscreen (-32000) never transitions to
    # visible even after setWindowBounds moves it on-screen. Enable focus
    # emulation on all page targets so document.visibilityState reports "visible".
    # Without this, sites with visibility-dependent auth (e.g. Supabase) may
    # enter infinite refresh loops that freeze the tab.
    for page in pages:
        page_ws = page.get("webSocketDebuggerUrl")
        if page_ws:
            _cdp(str(page_ws), "Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=2.0)

    bounds_resp = _cdp(ws, "Browser.getWindowBounds", {"windowId": window_id})
    bounds = ((bounds_resp.get("response") or {}).get("result") or {}).get("bounds") if bounds_resp.get("ok") else None
    return {
        "ok": ok,
        "visible": True,
        "windowId": window_id,
        "bounds": bounds,
        "verified": bool(bounds and bounds.get("windowState") == "normal"),
        "transport": (darwin or {}).get("transport") or "cdp",
        "darwin": darwin,
        "error": None if ok else f"setWindowBounds failed: {step2.get('error') or step2}",
    }
