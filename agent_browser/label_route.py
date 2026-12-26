"""Route facade commands to a specific Chrome instance by extension label via live bridge."""

from __future__ import annotations

from typing import Any

from agent_browser import live
from agent_browser.config import LIVE_PORT


def resolve_label_tab(
    label: str, *, port: int = LIVE_PORT, prefer_tab: str | int | None = None, follow_active: bool = False
) -> dict[str, Any]:
    """Require one unambiguous candidate, a verified pin or explicit active selection."""
    sessions = _get_sessions(port)
    if not sessions.get("ok"):
        return {"ok": False, "error": "live_bridge_unavailable", "detail": sessions}
    matching = [s for s in sessions.get("sessions", []) if s.get("label") == label]
    if not matching:
        available = list({s.get("label") for s in sessions.get("sessions", [])})
        return {"ok": False, "error": f"no sessions for label '{label}'", "available_labels": available}
    scriptable = [
        s
        for s in matching
        if not str(s.get("url") or "").startswith(("chrome://", "chrome-extension://", "devtools://"))
    ]
    if follow_active and prefer_tab is None:
        active_id = _active_tab_id(port, label)
        chosen = next((s for s in scriptable if str(s.get("id")) == str(active_id)), None)
        if active_id is None or chosen is None:
            return {"ok": False, "error": "active_tab_unavailable", "label": label}
        return {
            "ok": True,
            "pinned": False,
            "followedActive": True,
            "tab": {"id": chosen["id"], "url": chosen.get("url", ""), "title": chosen.get("title", "")},
        }
    listing = label_tabs(label, port=port)
    if not listing.get("ok") or not isinstance(listing.get("result"), list):
        return {"ok": False, "error": "live_tabs_unavailable", "label": label}
    live_ids = {str(t["id"]) for t in listing["result"] if isinstance(t, dict) and t.get("id") is not None}
    pool = [s for s in scriptable if str(s.get("id")) in live_ids]
    if not pool:
        return {"ok": False, "error": "no_live_tab", "label": label}
    if prefer_tab is not None:
        wanted = str(prefer_tab)
        for s in pool:
            if str(s.get("id")) == wanted:
                return {
                    "ok": True,
                    "pinned": True,
                    "tab": {"id": s["id"], "url": s.get("url", ""), "title": s.get("title", "")},
                }
        ids = [str(s.get("id")) for s in pool]
        return {"ok": False, "error": f"pinned tab '{wanted}' not found for label '{label}'", "available_ids": ids}
    if len(pool) != 1:
        return {"ok": False, "error": "tab_required", "available_ids": [str(s["id"]) for s in pool]}
    chosen = pool[0]
    return {
        "ok": True,
        "pinned": False,
        "followedActive": False,
        "tab": {"id": chosen["id"], "url": chosen.get("url", ""), "title": chosen.get("title", "")},
    }


def _active_tab_id(port: int, label: str) -> Any:
    """Each Chrome window can have an active tab. Never guess between windows."""
    data = label_tabs(label, port=port)
    rows = data.get("result")
    if not data.get("ok") or not isinstance(rows, list):
        return None
    active = [row.get("id") for row in rows if isinstance(row, dict) and row.get("active") is True]
    return active[0] if len(active) == 1 else None


def label_eval(
    label: str,
    expression: str,
    *,
    session_id: str | None = None,
    port: int = LIVE_PORT,
    timeout: float = 20.0,
    prefer_tab: str | int | None = None,
    follow_active: bool = False,
) -> dict[str, Any]:
    """Evaluate JS on a tab belonging to the given label."""
    if not session_id:
        tab = resolve_label_tab(label, port=port, prefer_tab=prefer_tab, follow_active=follow_active)
        if not tab.get("ok"):
            return tab
        session_id = str(tab["tab"].get("id") or "")
    if not session_id.isdecimal() or int(session_id) < 1:
        return {"ok": False, "error": "invalid_tab_id"}
    return _send_command(port, session_id, expression, timeout=timeout)


def label_navigate(
    label: str,
    url: str,
    *,
    session_id: str | None = None,
    port: int = LIVE_PORT,
    prefer_tab: str | int | None = None,
    follow_active: bool = False,
) -> dict[str, Any]:
    """Navigate a tab to a URL via the extension."""
    if not session_id:
        tab = resolve_label_tab(label, port=port, prefer_tab=prefer_tab, follow_active=follow_active)
        if not tab.get("ok"):
            return tab
        session_id = str(tab["tab"].get("id") or "")
    if not session_id.isdecimal() or int(session_id) < 1:
        return {"ok": False, "error": "invalid_tab_id"}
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
    return live.live_sessions(port)


def _send_command(port: int, session_id: str, code: Any, *, timeout: float = 10.0) -> dict[str, Any]:
    reply = live.live_execute(port, code, session_id=session_id, timeout=timeout)
    result = reply.get("result")
    if not reply.get("ok") or isinstance(result, dict) and result.get("success") is False:
        return {"ok": False, "error": "live_command_failed"}
    return {"ok": True, "result": result.get("data") if isinstance(result, dict) else result}
