from __future__ import annotations

import time
import uuid
from typing import Any
from urllib.parse import urlparse

from agent_browser import cdp
from agent_browser.config import (
    AB_PRIMARY_LEASE_TTL,
    AB_SECONDARY_LEASE_TTL,
    AB_SESSION_LEASE_TTL,
    BRIDGE_PORT,
    MAX_OWNED_TABS,
    SESSION_ID,
)
from agent_browser.process_fingerprint import (
    fingerprint as ppid_fingerprint,
)
from agent_browser.process_fingerprint import (
    session_owner_str,
)
from agent_browser.state import (
    add_owned_tabs,
    append_event,
    read_leases,
    read_owned_tabs,
    remove_lease,
    upsert_lease,
    write_owned_tabs,
)


def now_ts() -> float:
    return time.time()


def tab_id(tab: dict[str, Any]) -> str:
    return str(tab.get("id") or "")


def page_tabs(port: int = BRIDGE_PORT) -> list[dict[str, Any]]:
    return [tab for tab in cdp.tabs(port) if tab.get("type") == "page" and tab.get("id")]


def live_tab_ids(port: int = BRIDGE_PORT) -> set[str]:
    return {tab_id(tab) for tab in page_tabs(port)}


def url_host(url: str) -> str:
    try:
        return urlparse(url).hostname or ""
    except Exception:
        return ""


def urls_match(pattern: str, url: str) -> bool:
    if not pattern or pattern in {"current", "about:blank"}:
        return False
    if pattern == url or pattern in url:
        return True
    host = url_host(pattern)
    target_host = url_host(url)
    return bool(host and target_host and (target_host == host or target_host.endswith("." + host)))


def _session_id_for_owner(owner: str) -> str:
    return owner.removeprefix("session-") or SESSION_ID


def matching_tab(port: int, target: str, owner: str | None = None) -> dict[str, Any] | None:
    """Only shared pages may be matched without an explicit context lease."""
    if not owner:
        return None
    leases = {
        item["targetId"]: item
        for item in read_leases(owner=owner, port=port)["leases"]
        if item.get("targetId")
        and item.get("owner") == owner
        and item.get("port") == port
        and not item.get("contextId")
    }
    if not leases:
        return None
    available = [tab for tab in page_tabs(port) if tab_id(tab) in leases]
    if not target or target in {"current", "about:blank"}:
        return max(available, key=lambda t: leases[tab_id(t)].get("updatedAt", 0), default=None)
    exact = next((tab for tab in available if tab_id(tab) == target), None)
    return exact or next((tab for tab in available if urls_match(target, str(tab.get("url") or ""))), None)


def lease_for_target(
    target_id: str,
    purpose: str | None = None,
    owner: str | None = None,
    port: int | None = None,
) -> dict[str, Any] | None:
    for item in read_leases(target_id=target_id).get("leases", []):
        if not isinstance(item, dict) or str(item.get("targetId") or "") != target_id:
            continue
        if purpose and str(item.get("purpose") or "") != purpose:
            continue
        if owner and str(item.get("owner") or "") != owner:
            continue
        if port is not None and int(item.get("port") or BRIDGE_PORT) != int(port):
            continue
        return item


def target_ownership(target_id: str, owner: str | None = None, port: int | None = None) -> dict[str, Any]:
    expected_owner = owner or session_owner_str()
    lease = lease_for_target(target_id)
    if lease is None:
        return {"ok": False, "error": "target_unowned", "targetId": target_id, "owner": expected_owner}
    if str(lease.get("owner") or "") != expected_owner:
        return {
            "ok": False,
            "error": "target_owned_by_other_session",
            "targetId": target_id,
            "owner": expected_owner,
            "actualOwner": lease.get("owner"),
        }
    if port is not None and int(lease.get("port") or BRIDGE_PORT) != int(port):
        return {
            "ok": False,
            "error": "target_port_mismatch",
            "targetId": target_id,
            "owner": expected_owner,
            "expectedPort": int(port),
            "actualPort": int(lease.get("port") or BRIDGE_PORT),
        }
    return {"ok": True, "targetId": target_id, "owner": expected_owner, "lease": lease}


def gc_orphan_leases(port: int = BRIDGE_PORT, *, owner: str | None = None) -> dict[str, Any]:
    """Clean up leases whose tabs are gone or whose idle lease expired.

    Called from ensure_tab so each ab invocation does lightweight cleanup.
    Unlike the old gc_dead_ppid_leases, this does NOT kill tabs merely because
    the originating process exited. A tab is only closed when:
      (a) it no longer exists in Chrome (lease-only cleanup), or
      (b) it is unprotected and idle beyond its role-specific TTL.
    """
    closed: list[str] = []
    dropped: list[str] = []
    failed: list[str] = []
    # Take the lease snapshot first. Tabs acquired while Chrome is being queried
    # cannot be mistaken for stale leases by this collection pass.
    candidates = [
        item
        for item in read_leases(owner=owner, port=port).get("leases", [])
        if isinstance(item, dict)
        and item.get("leaseId")
        and item.get("targetId")
        and not item.get("contextId")
        and (owner is None or item.get("owner") == owner)
        and int(item.get("port") or BRIDGE_PORT) == int(port)
    ]
    result: dict[str, Any] = {"ok": True, "closedTabs": closed, "droppedLeases": dropped}
    if not candidates:
        return result
    rows = cdp.tab_snapshot(port)
    if rows is None:
        return {**result, "ok": False, "error": "tab_list_unavailable"}
    live_ids = {tab_id(row) for row in rows}
    now = now_ts()
    for item in candidates:
        tid, lease_id = str(item["targetId"]), str(item["leaseId"])
        if tid in live_ids:
            ttl = float(item.get("ttlSec") or AB_SESSION_LEASE_TTL)
            if item.get("protected") or ttl <= 0 or now - float(item.get("updatedAt") or 0) <= ttl:
                continue
            if lease_for_target(tid, owner=item.get("owner"), port=port) != item:
                continue
            if not cdp.close_tab(port, tid):
                failed.append(tid)
                continue
            closed.append(tid)
            append_event("tab.close", {"targetId": tid, "reason": "session_orphan"})
        if remove_lease(lease_id=lease_id, target_id=tid, owner=item.get("owner"), port=port):
            dropped.append(lease_id)
        else:
            failed.append(tid)
    if failed:
        result.update(ok=False, error="lease_cleanup_failed", failedTargets=failed)
    return result


def current_session_lease(
    port: int = BRIDGE_PORT, *, role: str | None = None, context_id: str | None = None
) -> dict[str, Any] | None:
    """Most recent live page, with primary selection scoped to a single profile or context."""
    if role == "primary" and context_id is None:
        context_id = ""
    me = session_owner_str()
    candidates = [
        item
        for item in read_leases(owner=me, port=port).get("leases", [])
        if isinstance(item, dict)
        and str(item.get("owner") or "") == me
        and int(item.get("port") or BRIDGE_PORT) == int(port)
        and (role is None or str(item.get("role") or "secondary") == role)
        and (context_id is None or item.get("contextId", "") == context_id)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda x: float(x.get("updatedAt") or 0), reverse=True)
    live_ids = live_tab_ids(port)
    for item in candidates:
        if str(item.get("targetId") or "") in live_ids:
            return item
    return None


def active_protected_target_ids(owner: str | None = None, port: int = BRIDGE_PORT) -> set[str]:
    resolved_owner = owner or session_owner_str()
    return {
        str(item["targetId"])
        for item in read_leases(owner=resolved_owner, port=port).get("leases", [])
        if item.get("owner") == resolved_owner
        and item.get("protected")
        and int(item.get("port") or BRIDGE_PORT) == int(port)
    }


def owned_view(port: int = BRIDGE_PORT, *, owner: str | None = None, tabs: list[dict] | None = None) -> dict[str, Any]:
    """Scope the indexed read to this owner. Use the caller's exact page snapshot."""
    live = live_tab_ids(port) if tabs is None else {tab_id(t) for t in tabs if t.get("type") == "page"}
    leases = read_leases(owner=owner or session_owner_str(), port=port)["leases"]
    owned = [row["targetId"] for row in leases if row["targetId"] in live]
    return {"owned": owned, "leases": leases}


def sync_owned_state(port: int = BRIDGE_PORT, *, owner: str | None = None) -> list[str]:
    resolved_owner = owner or session_owner_str()
    session_id = _session_id_for_owner(resolved_owner)
    live = live_tab_ids(port)
    all_owner_leases = [
        item
        for item in read_leases(owner=resolved_owner).get("leases", [])
        if isinstance(item, dict) and str(item.get("owner") or "") == resolved_owner
    ]
    lease_owned = [
        str(item.get("targetId") or "")
        for item in all_owner_leases
        if int(item.get("port") or BRIDGE_PORT) == int(port) and item.get("targetId") in live
    ]
    merged = list(dict.fromkeys(lease_owned))
    other_ports = [
        str(item.get("targetId") or "")
        for item in all_owner_leases
        if int(item.get("port") or BRIDGE_PORT) != int(port)
    ]
    write_owned_tabs(list(dict.fromkeys([*other_ports, *merged])), session_id)
    return merged


def _pick_eviction_candidates(
    owned: list[str], protected: set[str], max_owned: int, port: int = BRIDGE_PORT
) -> list[str]:
    """Evict only secondary/temp tabs, oldest first; primary tabs are stable."""
    overflow = max(len(owned) - int(max_owned), 0)
    if not overflow:
        return []
    leases = {item["targetId"]: item for item in read_leases(owner=session_owner_str(), port=port)["leases"]}
    by_owner: dict[str, list[tuple[str, float]]] = {}
    for tid in owned:
        if tid in protected:
            continue
        lease = leases.get(tid)
        if not lease or lease.get("protected"):
            continue
        owner = str(lease.get("owner") or "unknown")
        updated = float(lease.get("updatedAt") or 0)
        if lease.get("role") == "primary" or lease.get("contextId"):
            continue
        by_owner.setdefault(owner, []).append((tid, updated))
    evictable = [item for owner_tids in by_owner.values() for item in owner_tids]
    evictable.sort(key=lambda x: x[1])
    candidates = [tid for tid, _ in evictable[:overflow]]
    if len(candidates) < overflow:
        append_event("tab.cap_pressure", {"overflow": overflow, "evictable": len(evictable)})
    return candidates


def prune_owned_tabs(
    port: int = BRIDGE_PORT, *, max_owned: int = MAX_OWNED_TABS, reserve_slots: int = 0
) -> dict[str, Any]:
    owned = sync_owned_state(port)
    protected = active_protected_target_ids(port=port)
    target_limit = max(int(max_owned) - max(int(reserve_slots), 0), 0)
    candidates = _pick_eviction_candidates(owned, protected, target_limit, port)
    closed: list[str] = []
    for tid in candidates:
        if cdp.close_tab(port, tid):
            closed.append(tid)
            remove_lease(target_id=tid, port=port)
            append_event("tab.close", {"targetId": tid, "reason": "owned_gc"})
    final_owned = [tid for tid in sync_owned_state(port) if tid not in closed]
    return {
        "ownedBefore": len(owned),
        "ownedAfter": len(final_owned),
        "closed": closed,
        "protected": sorted(protected),
        "maxOwnedTabs": max_owned,
    }


def register_target_lease(
    target: dict[str, Any],
    *,
    owner: str | None = None,
    purpose: str = "general",
    policy: str = "reuse",
    ttl_sec: float = 0,
    protected: bool = False,
    role: str = "secondary",
    context_id: str = "",
    port: int = BRIDGE_PORT,
) -> dict[str, Any]:
    tid = tab_id(target)
    ppid, ppid_start = ppid_fingerprint()
    resolved_owner = owner or session_owner_str()
    session_id = _session_id_for_owner(resolved_owner)
    existing = lease_for_target(tid)
    conflicting = existing
    if conflicting and str(conflicting.get("owner") or "") != resolved_owner:
        raise RuntimeError(f"target_owned_by_other_session:{conflicting.get('owner')}:{tid}")
    owner_leases = [
        item
        for item in read_leases(owner=resolved_owner).get("leases", [])
        if isinstance(item, dict) and str(item.get("owner") or "") == resolved_owner
    ]
    if existing is None and len(owner_leases) >= MAX_OWNED_TABS:
        raise RuntimeError(f"tab_capacity_exhausted:{MAX_OWNED_TABS}")
    if context_id:
        from agent_browser import context_store

        ttl_sec = context_store.require(context_id, int(port), session=session_id)["ttl_sec"]
    # Primary demotion is atomic with the upsert, scoped by session, port and context.
    same_owner = bool(existing) and str(existing.get("owner") or "") == resolved_owner
    lease = {
        "leaseId": str(existing.get("leaseId") if existing else uuid.uuid4().hex),
        "targetId": tid,
        "owner": resolved_owner,
        "sessionId": session_id,
        "port": int(port),
        **({"contextId": context_id} if context_id else {}),
        "ownerPpid": int(existing.get("ownerPpid", ppid) if same_owner and existing else ppid),
        "ownerPpidStart": int(existing.get("ownerPpidStart", ppid_start) if same_owner and existing else ppid_start),
        "purpose": purpose or "general",
        "role": role,
        "policy": policy,
        "url": target.get("url") or "",
        "title": target.get("title") or "",
        "createdAt": float(existing.get("createdAt") or now_ts()) if same_owner and existing else now_ts(),
        "updatedAt": now_ts(),
        "ttlSec": float((ttl_sec or existing.get("ttlSec") or 0) if same_owner and existing else (ttl_sec or 0)),
        "protected": bool(protected or (same_owner and existing and existing.get("protected"))),
    }
    upsert_lease(lease)
    if tid:
        add_owned_tabs([tid], session_id)
    append_event(
        "target.lease",
        {
            "targetId": tid,
            "leaseId": lease["leaseId"],
            "owner": lease["owner"],
            "purpose": lease["purpose"],
            "policy": policy,
        },
    )
    return lease


def resolve_target(
    *,
    target: str,
    port: int = BRIDGE_PORT,
    open_policy: str = "reuse",
    owner: str | None = None,
    purpose: str = "general",
    ttl_sec: float = 0,
    protected: bool = False,
    role: str = "secondary",
    context_id: str = "",
) -> dict[str, Any]:
    target = target or "current"
    open_policy = open_policy or "reuse"
    created = False
    matched = "none"
    tab: dict[str, Any] | None = None
    resolved_owner = owner or session_owner_str()
    if context_id and open_policy != "new":
        raise ValueError("isolated_page_requires_exact_context")
    if open_policy in {"reuse", "reuse-or-new"}:
        tab = matching_tab(port, target, owner=resolved_owner)
        matched = "existing" if tab else "none"
    if tab is None and open_policy in {"new", "reuse-or-new", "temp"}:
        owned = sync_owned_state(port, owner=resolved_owner)
        if len(owned) >= MAX_OWNED_TABS:
            return {
                "ok": False,
                "error": "tab_capacity_exhausted",
                "maxOwnedTabs": MAX_OWNED_TABS,
                "ownedCount": len(owned),
                "recovery": "close or release a secondary target owned by this session",
            }
        new_url = target if target and target not in {"current"} else "about:blank"
        if context_id:
            from agent_browser.browser_context import new_page

            created_result = new_page(port, context_id)
        else:
            created_result = cdp.new_tab(port, new_url)
        if not created_result.get("ok"):
            return {"ok": False, "error": created_result.get("error") or "tab_open_failed"}
        tab = created_result.get("tab") if isinstance(created_result.get("tab"), dict) else {}
        created = True
        matched = "created"
    if tab is None:
        return {"ok": False, "error": "tab_no_match", "target": target, "openPolicy": open_policy}
    tid = tab_id(tab)
    effective_ttl = ttl_sec or (AB_PRIMARY_LEASE_TTL if role == "primary" else AB_SECONDARY_LEASE_TTL)
    try:
        lease = register_target_lease(
            tab,
            owner=resolved_owner,
            purpose=purpose,
            policy=open_policy,
            ttl_sec=effective_ttl,
            protected=protected,
            role=role,
            context_id=context_id,
            port=port,
        )
    except RuntimeError as exc:
        if created and tid:
            cdp.close_tab(port, tid)
        return {"ok": False, "error": str(exc).split(":", 1)[0], "detail": str(exc), "targetId": tid}
    if created and context_id and new_url != "about:blank":
        navigation = cdp.navigate_tab(port, tid, new_url)
        if not navigation.get("ok"):
            return {
                "ok": False,
                "error": "navigation_failed",
                "targetId": tid,
                "contextId": context_id,
                "detail": navigation,
                "lease": lease,
            }
        tab = {**tab, "url": new_url}
    owned_after = sync_owned_state(port, owner=resolved_owner)
    return {
        "ok": True,
        "target": {k: tab.get(k) for k in ("id", "type", "title", "url")},
        "targetId": tab_id(tab),
        "lease": lease,
        "created": created,
        "matched": matched,
        "tabCapacity": {
            "ownedCount": len(owned_after),
            "maxOwnedTabs": MAX_OWNED_TABS,
            "mode": "fail-closed",
        },
    }


def release_target(
    *,
    lease_id: str | None = None,
    target_id: str | None = None,
    close: bool = False,
    port: int = BRIDGE_PORT,
    owner: str | None = None,
    purpose: str | None = None,
) -> dict[str, Any]:
    resolved_owner = owner or session_owner_str()
    session_id = _session_id_for_owner(resolved_owner)
    if not lease_id and not target_id:
        return {
            "ok": False,
            "error": "invalid_args",
            "removed": [],
            "closed": [],
            "ownedCount": len(read_owned_tabs(session_id)),
        }
    lease = next(
        (
            item
            for item in read_leases(owner=resolved_owner, target_id=target_id, port=port).get("leases", [])
            if item.get("owner") == resolved_owner
            and int(item.get("port") or BRIDGE_PORT) == int(port)
            and (not lease_id or item.get("leaseId") == lease_id)
            and (not target_id or item.get("targetId") == target_id)
            and (purpose is None or item.get("purpose") == purpose)
        ),
        None,
    )
    result: dict[str, Any] = {
        "ok": False,
        "removed": [],
        "closed": [],
        "closeFailed": [],
        "ownedCount": len(read_owned_tabs(session_id)),
    }
    if not lease:
        return {**result, "error": "target_lease_not_found"}
    tid = str(lease["targetId"])
    if close:
        if not cdp.close_tab(port, tid):
            return {**result, "error": "tab_close_unconfirmed", "closeFailed": [tid]}
        result["closed"] = [tid]
    removed = remove_lease(
        lease_id=lease["leaseId"],
        target_id=tid,
        owner=resolved_owner,
        purpose=purpose,
        port=port,
    )
    if not removed:
        return {**result, "error": "target_lease_changed"}
    if close:
        append_event("tab.close", {"targetId": tid, "reason": "lease_release"})
    result = {**result, "ok": True, "removed": removed, "ownedCount": len(read_owned_tabs(session_id))}
    from .bridge_reaper import _marker, touch

    touch(port if _marker(port).exists() else None)
    return result
