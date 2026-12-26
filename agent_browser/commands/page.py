from __future__ import annotations

import time
from typing import Any

from agent_browser import cdp
from agent_browser.config import BRIDGE_PORT
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.target_lifecycle import resolve_target, target_ownership


def select_tab(
    port: int, *, url: str | None = None, target_id: str | None = None, open_new: bool = False
) -> dict[str, Any]:
    if open_new and url:
        resolved = resolve_target(target=url, port=port, open_policy="new", owner=session_owner_str(), purpose="page")
        if not resolved.get("ok"):
            return resolved
        return {
            "ok": True,
            "tab": resolved.get("target"),
            "owned": True,
            "tabGc": resolved.get("tabGc"),
            "lease": resolved.get("lease"),
            "matched": resolved.get("matched"),
        }
    tabs = cdp.tabs(port)
    if target_id:
        ownership = target_ownership(target_id, session_owner_str(), port)
        if not ownership.get("ok"):
            return {"ok": False, "tab": None, **ownership}
        tab = next((t for t in tabs if t.get("id") == target_id), None)
        if tab:
            return {"ok": True, "tab": tab, "error": None, "lease": ownership.get("lease")}
        return {"ok": False, "tab": None, "error": "tab_no_match", "targetId": target_id}
    if url:
        resolved = resolve_target(
            target=url, port=port, open_policy="reuse-or-new", owner=session_owner_str(), purpose="page"
        )
        if not resolved.get("ok"):
            return resolved
        return {
            "ok": True,
            "tab": resolved.get("target"),
            "owned": True,
            "tabGc": resolved.get("tabGc"),
            "lease": resolved.get("lease"),
            "matched": resolved.get("matched"),
            "created": resolved.get("created"),
        }
    return _sticky_or_first(tabs, port=port)


def _sticky_or_first(tabs: list[dict[str, Any]], *, port: int = BRIDGE_PORT) -> dict[str, Any]:
    """Pick only a sticky/current tab leased to the current session."""
    page_tabs = [t for t in tabs if t.get("type") == "page"]
    try:
        from agent_browser.state import read_refs

        sticky_id = read_refs(port=port).get("targetId")
    except Exception:
        return {"ok": False, "tab": None, "error": "refs_unavailable"}
    if sticky_id:
        ownership = target_ownership(str(sticky_id), session_owner_str(), port)
        if not ownership.get("ok"):
            return {"ok": False, "tab": None, **ownership}
        sticky = next((t for t in page_tabs if t.get("id") == sticky_id), None)
        if sticky:
            return {"ok": True, "tab": sticky, "error": None, "lease": ownership.get("lease")}
        return {"ok": False, "tab": None, "error": "stale_sticky_target", "targetId": sticky_id}
    from agent_browser.target_lifecycle import current_session_lease

    lease = current_session_lease(port)
    if lease:
        tab = next((item for item in page_tabs if item.get("id") == lease.get("targetId")), None)
        if tab:
            return {"ok": True, "tab": tab, "error": None, "lease": lease}
    return {"ok": False, "tab": None, "error": "session_has_no_tab_lease"}


def wait_ready(port: int, target_id: str, *, timeout: float = 10.0, expected_url: str | None = None) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        result = cdp.eval_tab(
            port, target_id, "({url:location.href, readyState:document.readyState, title:document.title})", timeout=5
        )
        value = (
            result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
        )
        if isinstance(value, dict):
            last = value
            if (
                not expected_url or (expected_url == "about:blank") == (value.get("url") == "about:blank")
            ) and value.get("readyState") in {
                "interactive",
                "complete",
            }:
                return {"ok": True, "state": value}
        time.sleep(0.3)
    return {"ok": False, "state": last}
