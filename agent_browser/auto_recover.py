"""Auto-recovery: ensure bridge, tab, and retry for facade commands."""

from __future__ import annotations

import time
from typing import Any

from agent_browser import cdp
from agent_browser.config import BRIDGE_PORT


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


def _is_instance_port(port: int) -> bool:
    from agent_browser.instances import INSTANCE_PORT_BASE, load_instances

    try:
        port_i = int(port)
    except (TypeError, ValueError):
        return False
    if port_i >= INSTANCE_PORT_BASE:
        return True
    return any(int(entry.get("port") or 0) == port_i for entry in load_instances().values())


def ensure_bridge(port: int = BRIDGE_PORT) -> dict[str, Any]:
    from agent_browser.bridge import (
        _terminate_stale_chrome_posix,
        extension_port_unhealthy,
        set_extension_health,
    )

    if cdp.version(port):
        if not extension_port_unhealthy(port):
            return {"ok": True, "source": "existing"}
        from agent_browser.browser_context import in_use
        from agent_browser.config import CHROME_PORT

        ports = {BRIDGE_PORT, CHROME_PORT} if port in {BRIDGE_PORT, CHROME_PORT} else {port}
        if any(in_use(p) for p in ports):
            return {"ok": False, "error": "browser_has_context_leases", "port": port}
        killed = _terminate_stale_chrome_posix(port)
        if killed.get("port_alive"):
            return {
                "ok": False,
                "error": "extension_load_failed",
                "port": port,
                "leftover": True,
                "killed": killed,
            }
        set_extension_health(port, ok=True)
    if _is_instance_port(port):
        return {
            "ok": False,
            "error": "instance_not_running",
            "port": port,
            "recovery": "agent-browser-cli instance-up --name <n> ",
        }

    from agent_browser.bridge import ensure_bridge as _bridge_up

    result = _bridge_up(port=port)
    if result.get("ok"):
        return {"ok": True, "source": "auto_started"}
    if result.get("error") == "extension_load_failed":
        return {"ok": False, "error": "extension_load_failed", "detail": result}

    time.sleep(2.0)
    if cdp.version(port):
        return {"ok": True, "source": "delayed_start"}
    return {"ok": False, "error": "bridge_start_failed", "detail": result}


def ensure_tab(
    port: int = BRIDGE_PORT,
    *,
    url: str | None = None,
    new_tab: bool = False,
    target_id: str | None = None,
    context_id: str = "",
) -> dict[str, Any]:
    if target_id and new_tab:
        return {"ok": False, "error": "conflicting_tab_selection"}
    bridge = ensure_bridge(port)
    if not bridge["ok"]:
        return bridge

    from agent_browser.process_fingerprint import session_owner_str
    from agent_browser.state import read_refs, touch_lease
    from agent_browser.target_lifecycle import (
        current_session_lease,
        gc_orphan_leases,
        register_target_lease,
        resolve_target,
        target_ownership,
    )

    if target_id:
        from agent_browser.commands.page import select_tab

        selected = select_tab(port, target_id=target_id)
        if not selected["ok"]:
            return selected
        lease = touch_lease(selected["lease"]["leaseId"], session_owner_str())
        if not lease or lease.get("targetId") != target_id or int(lease.get("port") or BRIDGE_PORT) != port:
            return {"ok": False, "error": "stale_target_lease", "targetId": target_id}
        if url:
            navigated = cdp.navigate_tab(port, target_id, url)
            if not navigated.get("ok"):
                return {"ok": False, "error": "navigation_failed", "detail": navigated}
        return {**selected, "lease": lease, "source": "pinned"}

    sticky_id = None if url else read_refs(port=port).get("targetId")
    gc = gc_orphan_leases(port, owner=session_owner_str())
    if gc.get("ok") is False:
        return gc
    _adopt_owned_popups(port)

    if url:
        role = "secondary" if new_tab else "primary"
        purpose = f"go-{role}"
        if not new_tab:
            primary = (current_session_lease(port, role="primary", context_id=context_id)
                       if context_id else current_session_lease(port, role="primary"))
            if primary:
                target_id = str(primary.get("targetId") or "")
                tab = next((item for item in cdp.tabs(port) if str(item.get("id") or "") == target_id), None)
                if tab:
                    navigated = cdp.navigate_tab(port, target_id, url)
                    if not navigated.get("ok"):
                        return {"ok": False, "error": "navigation_failed", "detail": navigated}
                    tab = {**tab, "url": url}
                    lease = register_target_lease(
                        tab,
                        owner=session_owner_str(),
                        purpose=str(primary.get("purpose") or purpose),
                        policy="reuse-primary",
                        ttl_sec=float(primary.get("ttlSec") or 0),
                        protected=bool(primary.get("protected")),
                        role="primary",
                        context_id=context_id,
                        port=port,
                    )
                    _bypass_csp(port, target_id)
                    return {"ok": True, "tab": tab, "lease": lease, "source": "primary_reused"}

        resolved = resolve_target(
            target=url,
            port=port,
            open_policy="new",
            owner=session_owner_str(),
            purpose=purpose,
            role=role,
            context_id=context_id,
        )
        if resolved.get("ok"):
            _bypass_csp(port, resolved["target"]["id"])
            return {
                "ok": True,
                "tab": resolved["target"],
                "lease": resolved.get("lease"),
                "source": "secondary_opened" if new_tab else "primary_opened",
            }
        return {"ok": False, "error": resolved.get("error", "tab_open_failed"), "detail": resolved,
                **({"targetId": resolved["targetId"]} if resolved.get("targetId") else {})}

    # Never replace the requested sticky target after GC or concurrent updates.
    if sticky_id:
        ownership = target_ownership(str(sticky_id), session_owner_str(), port)
        if not ownership.get("ok"):
            return {
                "ok": False,
                "error": "sticky_target_not_owned",
                "targetId": sticky_id,
                "detail": ownership,
                "recovery": "agent-browser-cli go <url>",
            }
        tabs = cdp.tabs(port)
        tab = next((t for t in tabs if t.get("id") == sticky_id), None)
        if tab:
            lease = ownership.get("lease") or {}
            lease_id = str(lease.get("leaseId") or "")
            refreshed = touch_lease(lease_id, session_owner_str()) if lease_id else None
            if refreshed:
                return {"ok": True, "tab": tab, "lease": refreshed, "source": "sticky"}
        return {"ok": False, "error": "stale_sticky_target", "targetId": sticky_id}

    own_lease = current_session_lease(port)
    if own_lease:
        tabs = cdp.tabs(port)
        own_tid = str(own_lease.get("targetId") or "")
        tab = next((t for t in tabs if t.get("id") == own_tid), None)
        if tab:
            lease_id = str(own_lease.get("leaseId") or "")
            refreshed = touch_lease(lease_id, session_owner_str()) if lease_id else None
            if refreshed:
                return {"ok": True, "tab": tab, "lease": refreshed, "source": "session_lease"}

    return {
        "ok": False,
        "error": "session_has_no_tab_lease",
        "sessionOwner": session_owner_str(),
        "recovery": "agent-browser-cli go <url>",
    }


def _adopt_owned_popups(port: int, *, snapshot: tuple[dict, set[str]] | None = None) -> list[str]:
    """Require an exact opener in shared space. Our disposable contexts also own noopener pages."""
    from agent_browser import browser_context, context_store
    from agent_browser.config import AB_SECONDARY_LEASE_TTL
    from agent_browser.process_fingerprint import session_owner_str
    from agent_browser.state import read_leases
    from agent_browser.target_lifecycle import lease_for_target, register_target_lease

    owner = session_owner_str()
    owned = {row["targetId"]: row.get("contextId", "") for row in read_leases(owner=owner, port=port)["leases"]}
    valid = {row["context_id"] for row in context_store.owned(port)
             if not row["error"] and time.time() - row["updated_at"] < row["ttl_sec"]}
    if not owned and not valid:
        return []
    targets, isolated = snapshot or browser_context.inventory(port)
    adopted: list[str] = []
    for tid, item in targets.items():
        opener = item.get("openerId", "")
        if item.get("type") != "page" or tid in owned:
            continue
        cid = item.get("browserContextId")
        if not cid:
            continue
        scope = cid if cid in isolated else ""
        if scope and scope not in valid:
            continue
        if opener and opener in targets:
            if owned.get(opener) != scope or targets[opener].get("browserContextId") != cid:
                continue
        elif not scope:
            continue
        else:
            opener = ""
        if lease_for_target(tid):
            continue
        try:
            register_target_lease(
                {**item, "id": tid}, owner=owner, purpose=f"popup:{opener}" if opener else "context-page",
                policy="opener-owned" if opener else "context-owned",
                ttl_sec=AB_SECONDARY_LEASE_TTL, role="secondary", context_id=scope, port=port,
            )
        except RuntimeError as exc:
            if str(exc).startswith("tab_capacity_exhausted"):
                break
            raise
        adopted.append(tid)
    return adopted
