"""Route facade commands to a specific Chrome instance by extension label via live bridge."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from agent_browser.config import LIVE_PORT


def resolve_label_tab(label: str, *, port: int = LIVE_PORT, prefer_tab: str | int | None = None, follow_active: bool = False) -> dict[str, Any]:
    """Find a tab for a given label.

    Default is the most recently registered scriptable session (the tab this
    CLI opened last), so agent work never rides the user's active tab. Set
    follow_active=True to follow the user's current tab instead.
    prefer_tab pins a specific session id and overrides both.
    """
    sessions = _get_sessions(port)
    if not sessions.get("ok"):
        return {"ok": False, "error": "live_bridge_unavailable", "detail": sessions}
    matching = [s for s in sessions.get("sessions", []) if s.get("label") == label]
    if not matching:
        available = list({s.get("label") for s in sessions.get("sessions", [])})
        return {"ok": False, "error": f"no sessions for label '{label}'", "available_labels": available}
    scriptable = [
        s for s in matching
        if not str(s.get("url") or "").startswith(("chrome://", "chrome-extension://", "devtools://"))
    ]
    pool = scriptable or matching
    # Reconcile against the extension's live tab list so closed tabs registered
    # as sessions never get routed to. Best-effort: on tabs-command failure the
    # un-reconciled pool is used as before.
    live = label_tabs(label, port=port)
    if live.get("ok") and isinstance(live.get("result"), list):
        live_ids = {str(t.get("id")) for t in live["result"] if isinstance(t, dict)}
        if live_ids:
            reconciled = [s for s in pool if str(s.get("id")) in live_ids]
            pool = reconciled or pool
    if prefer_tab is not None:
        wanted = str(prefer_tab)
        for s in pool:
            if str(s.get("id")) == wanted:
                return {"ok": True, "pinned": True, "tab": {"id": s["id"], "url": s.get("url", ""), "title": s.get("title", "")}}
        ids = [str(s.get("id")) for s in pool]
        return {"ok": False, "error": f"pinned tab '{wanted}' not found for label '{label}'", "available_ids": ids}
    chosen = pool[-1]
    if follow_active:
        active_id = _active_tab_id(port, str(matching[0]["id"]))
        if active_id is not None:
            for s in pool:
                if str(s.get("id")) == str(active_id):
                    chosen = s
                    break
    return {"ok": True, "pinned": False, "followedActive": bool(follow_active), "tab": {"id": chosen["id"], "url": chosen.get("url", ""), "title": chosen.get("title", "")}}


def _active_tab_id(port: int, session_id: str) -> Any:
    """Chrome's active tab in this browser. None if the tabs command fails."""
    data = _send_command(port, session_id, {"cmd": "tabs"}, timeout=5.0)
    result = data.get("result")
    if not isinstance(result, list):
        return None
    for tab in result:
        if tab.get("active") and str(tab.get("url") or "").startswith(("http://", "https://")):
            return tab.get("id")
    for tab in result:
        if tab.get("active"):
            return tab.get("id")
    return None


def list_label_tabs(label: str, *, port: int = LIVE_PORT) -> list[dict[str, Any]]:
    sessions = _get_sessions(port)
    if not sessions.get("ok"):
        return []
    return [s for s in sessions.get("sessions", []) if s.get("label") == label]


def label_eval(label: str, expression: str, *, session_id: str | None = None, port: int = LIVE_PORT, timeout: float = 20.0, prefer_tab: str | int | None = None, follow_active: bool = False) -> dict[str, Any]:
    """Evaluate JS on a tab belonging to the given label."""
    if not session_id:
        tab = resolve_label_tab(label, port=port, prefer_tab=prefer_tab, follow_active=follow_active)
        if not tab.get("ok"):
            return tab
        session_id = tab["tab"]["id"]
    return _send_command(port, session_id, expression, timeout=timeout)


def label_cdp(label: str, method: str, params: dict | None = None, *, session_id: str | None = None, port: int = LIVE_PORT, timeout: float = 10.0, prefer_tab: str | int | None = None, follow_active: bool = False) -> dict[str, Any]:
    """Send a CDP command to a tab belonging to the given label via extension's chrome.debugger."""
    if not session_id:
        tab = resolve_label_tab(label, port=port, prefer_tab=prefer_tab, follow_active=follow_active)
        if not tab.get("ok"):
            return tab
        session_id = tab["tab"]["id"]
    code = {"cmd": "cdp", "method": method, "params": params or {}, "tabId": int(session_id)}
    return _send_command(port, session_id, code, timeout=timeout)


def label_navigate(label: str, url: str, *, session_id: str | None = None, port: int = LIVE_PORT, prefer_tab: str | int | None = None, follow_active: bool = False) -> dict[str, Any]:
    """Navigate a tab to a URL via the extension."""
    if not session_id:
        tab = resolve_label_tab(label, port=port, prefer_tab=prefer_tab, follow_active=follow_active)
        if not tab.get("ok"):
            return tab
        session_id = tab["tab"]["id"]
    code = {"cmd": "cdp", "method": "Page.navigate", "params": {"url": url}, "tabId": int(session_id)}
    return _send_command(port, session_id, code, timeout=15.0)


def label_tabs(label: str, *, port: int = LIVE_PORT) -> dict[str, Any]:
    """List all tabs for a label via the extension's tabs API.

    Retries across the label's sessions so a dead first registration does not
    break the listing.
    """
    sessions = _get_sessions(port)
    if not sessions.get("ok"):
        return sessions
    matching = [s for s in sessions.get("sessions", []) if s.get("label") == label]
    if not matching:
        return {"ok": False, "error": f"no sessions for label '{label}'"}
    code = {"cmd": "tabs"}
    last: dict[str, Any] = {}
    for s in matching:
        last = _send_command(port, s["id"], code, timeout=5.0)
        if last.get("ok") and last.get("result") is not None:
            return last
    return last


def _get_sessions(port: int) -> dict[str, Any]:
    try:
        body = json.dumps({"cmd": "get_all_sessions"}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/link", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        return {"ok": True, "sessions": data.get("r", [])}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _send_command(port: int, session_id: str, code: Any, *, timeout: float = 10.0) -> dict[str, Any]:
    payload = {"cmd": "execute_js", "sessionId": session_id, "code": code, "timeout": timeout}
    try:
        body = json.dumps(payload, ensure_ascii=False).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/link", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout + 5) as resp:
            data = json.loads(resp.read())
        result = data.get("r", {})
        if isinstance(result, dict) and result.get("error"):
            return {"ok": False, "error": result["error"]}
        return {"ok": True, "result": result.get("data") if isinstance(result, dict) else result}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
