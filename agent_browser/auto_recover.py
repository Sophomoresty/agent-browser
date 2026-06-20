"""Auto-recovery: ensure bridge, tab, and retry for facade commands."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, TypeVar

from agent_browser import cdp
from agent_browser.config import BRIDGE_PORT

T = TypeVar("T")


def _bypass_csp(port: int, target_id: str) -> None:
    """Best-effort: disable CSP on the tab so injected scripts (simphtml,
    monitor) run on strict-CSP sites. Failure is harmless and ignored. Called
    explicitly by injection paths (look/go snapshot) rather than on every
    ensure_tab, so plain do/eval/wait don't pay the per-call CDP round trip."""
    if not target_id:
        return
    try:
        cdp.tab_cdp_call(port, target_id, "Page.setBypassCSP", {"enabled": True}, timeout=4.0)
    except Exception:
        pass


def ensure_bridge(port: int = BRIDGE_PORT) -> dict[str, Any]:
    tabs = cdp.tabs(port)
    if tabs:
        return {"ok": True, "source": "existing"}

    from agent_browser.bridge import ensure_bridge as _bridge_up

    result = _bridge_up(port=port)
    if result.get("ok"):
        return {"ok": True, "source": "auto_started"}

    time.sleep(2.0)
    tabs = cdp.tabs(port)
    if tabs:
        return {"ok": True, "source": "delayed_start"}
    return {"ok": False, "error": "bridge_start_failed", "detail": result}


def ensure_tab(port: int = BRIDGE_PORT, *, url: str | None = None, reuse: bool = False) -> dict[str, Any]:
    bridge = ensure_bridge(port)
    if not bridge["ok"]:
        return bridge

    from agent_browser.commands.page import select_tab
    from agent_browser.target_lifecycle import (
        current_ppid_lease,
        gc_dead_ppid_leases,
        page_tabs,
        resolve_target,
    )

    # Each invocation cleans up tabs whose owning conversation process is
    # gone. This is what keeps the managed Chrome from accumulating dead
    # tabs across conversations -- every ab call is itself the gc.
    gc_dead_ppid_leases(port)

    if url:
        # Default: open a NEW tab so concurrent conversations never
        # overwrite each other's pages. --reuse is opt-in for the rare
        # case where the caller really wants to navigate the existing tab.
        if reuse:
            selected = select_tab(port, url=url)
            if selected.get("ok"):
                return {"ok": True, "tab": selected["tab"], "source": "reused"}
        from agent_browser.commands.page import wait_ready

        resolved = resolve_target(target=url, port=port, open_policy="new", purpose="go")
        if resolved.get("ok"):
            time.sleep(0.8)
            _bypass_csp(port, resolved["target"]["id"])
            wait_ready(port, resolved["target"]["id"], timeout=8.0, expected_url=url)
            return {"ok": True, "tab": resolved["target"], "source": "auto_opened"}
        return {"ok": False, "error": "tab_open_failed", "url": url, "detail": resolved}

    # No URL: facade follow-up command (look/do/eval/...). First honor the
    # current AB_SESSION_ID sticky tab, then fall back to the conversation-wide
    # ppid lease. This preserves multi-session isolation inside one Codex
    # conversation while keeping legacy single-session flows working.
    from agent_browser.state import read_refs

    refs_state = read_refs()
    sticky_id = refs_state.get("targetId")
    if sticky_id:
        tabs = cdp.tabs(port)
        tab = next((t for t in tabs if t.get("id") == sticky_id), None)
        if tab:
            return {"ok": True, "tab": tab, "source": "sticky"}

    own_lease = current_ppid_lease(port)
    if own_lease:
        tabs = cdp.tabs(port)
        own_tid = str(own_lease.get("targetId") or "")
        tab = next((t for t in tabs if t.get("id") == own_tid), None)
        if tab:
            return {"ok": True, "tab": tab, "source": "ppid_lease"}

    pages = page_tabs(port)
    if pages:
        # Fallback: no sticky/lease hit for this conversation process, but a
        # page tab is alive. Each CLI invocation is a fresh process whose ppid
        # differs from the `go` that opened/navigated the tab, so that lease
        # was gc'd above and the sticky targetId may resolve to nothing.
        # Attach to the surviving tab (same approach storage-find uses) so
        # follow-up look/do/eval work in normal CLI flows. Prefer the tab whose
        # URL contains the last `go` URL, else the first page tab, to avoid
        # grabbing an unrelated tab when more than one is open.
        last_url = str(refs_state.get("url") or "")
        chosen = (
            next((p for p in pages if last_url and last_url in (p.get("url") or "")), None)
            or pages[0]
        )
        return {"ok": True, "tab": chosen, "source": "fallback_page"}
    return {"ok": False, "error": "no_tabs_available", "recovery": "agent-browser-cli go <url>"}


def with_retry(fn: Callable[[], T], *, max_retries: int = 2, delay: float = 1.0) -> T:
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            result = fn()
            if isinstance(result, dict) and result.get("ok") is False:
                if attempt < max_retries:
                    time.sleep(delay)
                    continue
            return result
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(delay)
    raise last_exc or RuntimeError("retry exhausted")
