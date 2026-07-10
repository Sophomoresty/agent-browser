from __future__ import annotations

import time
import uuid
from typing import Any
from urllib.parse import urlparse

from agent_browser import bridge, cdp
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
    prune_expired_leases,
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


def _owned_live_target_ids(port: int, owner: str) -> set[str]:
    live = live_tab_ids(port)
    ids: set[str] = set()
    if not owner:
        return ids
    for item in read_leases().get("leases", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("owner") or "") != owner:
            continue
        if int(item.get("port") or BRIDGE_PORT) != port:
            continue
        tid = str(item.get("targetId") or "")
        if tid and tid in live:
            ids.add(tid)
    return ids


def matching_tab(port: int, target: str, owner: str | None = None) -> dict[str, Any] | None:
    if not owner:
        return None
    if not target or target in {"current", "about:blank"}:
        current = current_session_lease(port) if owner == session_owner_str() else None
        if current is None:
            candidates = [
                item
                for item in read_leases().get("leases", [])
                if isinstance(item, dict) and str(item.get("owner") or "") == owner
                and int(item.get("port") or BRIDGE_PORT) == int(port)
            ]
            candidates.sort(key=lambda item: float(item.get("updatedAt") or 0), reverse=True)
            current = candidates[0] if candidates else None
        current_id = str((current or {}).get("targetId") or "")
        return next((tab for tab in page_tabs(port) if tab_id(tab) == current_id), None)
    allowed_ids = _owned_live_target_ids(port, owner)
    if not allowed_ids:
        return None
    for tab in page_tabs(port):
        if tab_id(tab) not in allowed_ids:
            continue
        if tab_id(tab) == target:
            return tab
    for tab in page_tabs(port):
        if tab_id(tab) not in allowed_ids:
            continue
        if urls_match(target, str(tab.get("url") or "")):
            return tab
    return None


def lease_for_target(
    target_id: str,
    purpose: str | None = None,
    owner: str | None = None,
    port: int | None = None,
) -> dict[str, Any] | None:
    for item in read_leases().get("leases", []):
        if not isinstance(item, dict) or str(item.get("targetId") or "") != target_id:
            continue
        if purpose and str(item.get("purpose") or "") != purpose:
            continue
        if owner and str(item.get("owner") or "") != owner:
            continue
        if port is not None and int(item.get("port") or BRIDGE_PORT) != int(port):
            continue
        return item


def target_ownership(
    target_id: str, owner: str | None = None, port: int | None = None
) -> dict[str, Any]:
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
    affected_sessions: set[str] = set()
    live_ids = live_tab_ids(port)
    now = now_ts()
    for item in list(read_leases().get("leases", [])):
        if not isinstance(item, dict):
            continue
        if owner is not None and str(item.get("owner") or "") != owner:
            continue
        if int(item.get("port") or BRIDGE_PORT) != int(port):
            continue
        session_id = str(
            item.get("sessionId")
            or _session_id_for_owner(str(item.get("owner") or ""))
        )
        tid = str(item.get("targetId") or "")
        lease_id = str(item.get("leaseId") or "")
        if tid and tid not in live_ids:
            remove_lease(lease_id=lease_id or None, target_id=tid or None, port=port)
            dropped.append(lease_id or tid)
            affected_sessions.add(session_id)
            continue
        if item.get("protected"):
            continue
        ttl = float(item.get("ttlSec") or AB_SESSION_LEASE_TTL)
        idle = now - float(item.get("updatedAt") or 0)
        if ttl > 0 and idle > ttl:
            if tid and cdp.close_tab(port, tid):
                closed.append(tid)
                append_event("tab.close", {"targetId": tid, "reason": "session_orphan"})
            remove_lease(lease_id=lease_id or None, target_id=tid or None, port=port)
            dropped.append(lease_id or tid)
            affected_sessions.add(session_id)
    if affected_sessions:
        for session_id in affected_sessions:
            if session_id:
                write_owned_tabs(
                    [tid for tid in read_owned_tabs(session_id) if tid not in set(closed)],
                    session_id,
                )
    return {"closedTabs": closed, "droppedLeases": dropped}


def current_session_lease(port: int = BRIDGE_PORT, *, role: str | None = None) -> dict[str, Any] | None:
    """Most-recently-updated lease owned by the current session whose tab is alive."""
    me = session_owner_str()
    candidates = [
        item
        for item in read_leases().get("leases", [])
        if isinstance(item, dict)
        and str(item.get("owner") or "") == me
        and int(item.get("port") or BRIDGE_PORT) == int(port)
        and (role is None or str(item.get("role") or "secondary") == role)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda x: float(x.get("updatedAt") or 0), reverse=True)
    live_ids = live_tab_ids(port)
    for item in candidates:
        if str(item.get("targetId") or "") in live_ids:
            return item
    return None


def active_protected_target_ids(
    owner: str | None = None, port: int = BRIDGE_PORT
) -> set[str]:
    expired, protected = lease_expiry_and_protection(
        prune_expired=True, owner=owner or session_owner_str(), port=port
    )
    return protected


def expired_lease_target_ids(
    owner: str | None = None, port: int = BRIDGE_PORT
) -> set[str]:
    expired, protected = lease_expiry_and_protection(
        prune_expired=True, owner=owner or session_owner_str(), port=port
    )
    return expired


def lease_expiry_and_protection(
    *, prune_expired: bool = True, owner: str | None = None, port: int | None = None
) -> tuple[set[str], set[str]]:
    now = now_ts()
    expired: set[str] = set()
    protected: set[str] = set()
    if prune_expired:
        return prune_expired_leases(now, owner, port)
    for item in read_leases().get("leases", []):
        if not isinstance(item, dict):
            continue
        if owner is not None and str(item.get("owner") or "") != owner:
            continue
        if port is not None and int(item.get("port") or BRIDGE_PORT) != int(port):
            continue
        ttl = float(item.get("ttlSec") or 0)
        updated = float(item.get("updatedAt") or 0)
        tid = str(item.get("targetId") or "")
        if ttl > 0 and updated > 0 and now - updated > ttl:
            expired.add(tid)
        elif tid and item.get("protected"):
            protected.add(tid)
    return expired, protected


def owned_view(port: int = BRIDGE_PORT, *, owner: str | None = None) -> dict[str, Any]:
    resolved_owner = owner or session_owner_str()
    session_id = _session_id_for_owner(resolved_owner)
    live = live_tab_ids(port)
    indexed = [str(tid) for tid in read_owned_tabs(session_id) if str(tid)]
    all_leases = [item for item in read_leases().get("leases", []) if isinstance(item, dict)]
    leases = [
        item
        for item in all_leases
        if str(item.get("owner") or "") == resolved_owner
        and int(item.get("port") or BRIDGE_PORT) == int(port)
    ]
    current_lease_ids = {str(item.get("targetId") or "") for item in leases}
    raw_owned = [target_id for target_id in indexed if target_id in current_lease_ids]
    lease_owned = [str(item.get("targetId") or "") for item in leases if str(item.get("targetId") or "") in live]
    owned = list(dict.fromkeys(lease_owned))
    expired, protected = lease_expiry_and_protection(
        prune_expired=False, owner=resolved_owner, port=port
    )
    return {
        "live": live,
        "rawOwned": raw_owned,
        "owned": owned,
        "staleOwned": [tid for tid in raw_owned if tid not in live],
        "leases": leases,
        "foreignOwned": {
            str(item.get("targetId") or "")
            for item in all_leases
            if str(item.get("owner") or "") != resolved_owner
            and int(item.get("port") or BRIDGE_PORT) == int(port)
        },
        "expired": expired,
        "protected": protected,
    }


def sync_owned_state(port: int = BRIDGE_PORT, *, owner: str | None = None) -> list[str]:
    resolved_owner = owner or session_owner_str()
    session_id = _session_id_for_owner(resolved_owner)
    live = live_tab_ids(port)
    all_owner_leases = [
        item
        for item in read_leases().get("leases", [])
        if isinstance(item, dict) and str(item.get("owner") or "") == resolved_owner
    ]
    lease_owned = [
        str(item.get("targetId") or "")
        for item in all_owner_leases
        if int(item.get("port") or BRIDGE_PORT) == int(port)
        and item.get("targetId") in live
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
    leases = {
        str(item.get("targetId") or ""): item
        for item in read_leases().get("leases", [])
        if isinstance(item, dict)
    }
    by_owner: dict[str, list[tuple[str, float]]] = {}
    for tid in owned:
        if tid in protected:
            continue
        lease = leases.get(tid)
        owner = str(lease.get("owner") or "unknown") if lease else "unknown"
        updated = float(lease.get("updatedAt") or 0) if lease else 0.0
        role = str(lease.get("role") or "secondary") if lease else "secondary"
        if role == "primary":
            continue
        by_owner.setdefault(owner, []).append((tid, updated))
    evictable = [item for owner_tids in by_owner.values() for item in owner_tids]
    evictable.sort(key=lambda x: x[1])
    overflow = max(len(owned) - int(max_owned), 0)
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


def enforce_owned_limit(
    port: int = BRIDGE_PORT,
    *,
    max_owned: int = MAX_OWNED_TABS,
    exclude: set[str] | None = None,
) -> dict[str, Any]:
    owned = sync_owned_state(port)
    protected = active_protected_target_ids(port=port) | set(exclude or set())
    candidates = _pick_eviction_candidates(owned, protected, max_owned, port)
    closed: list[str] = []
    for tid in candidates:
        if cdp.close_tab(port, tid):
            closed.append(tid)
            remove_lease(target_id=tid, port=port)
            append_event("tab.close", {"targetId": tid, "reason": "owned_gc"})
    final_owned = [tid for tid in sync_owned_state(port) if tid not in set(closed)]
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
    port: int = BRIDGE_PORT,
) -> dict[str, Any]:
    tid = tab_id(target)
    ppid, ppid_start = ppid_fingerprint()
    resolved_owner = owner or session_owner_str()
    session_id = _session_id_for_owner(resolved_owner)
    existing = lease_for_target(tid)
    conflicting = existing
    if conflicting and str(conflicting.get("owner") or "") != resolved_owner:
        raise RuntimeError(
            f"target_owned_by_other_session:{conflicting.get('owner')}:{tid}"
        )
    owner_leases = [
        item
        for item in read_leases().get("leases", [])
        if isinstance(item, dict) and str(item.get("owner") or "") == resolved_owner
    ]
    if existing is None and len(owner_leases) >= MAX_OWNED_TABS:
        raise RuntimeError(f"tab_capacity_exhausted:{MAX_OWNED_TABS}")
    if role == "primary":
        for item in owner_leases:
            if (
                str(item.get("role") or "") == "primary"
                and str(item.get("targetId") or "") != tid
            ):
                upsert_lease(
                    {
                        **item,
                        "role": "secondary",
                        "policy": "primary-demoted",
                        "updatedAt": now_ts(),
                        "ttlSec": AB_SECONDARY_LEASE_TTL,
                    }
                )
    same_owner = bool(existing) and str(existing.get("owner") or "") == resolved_owner
    lease = {
        "leaseId": str(existing.get("leaseId") if existing else uuid.uuid4().hex),
        "targetId": tid,
        "owner": resolved_owner,
        "sessionId": session_id,
        "port": int(port),
        "ownerPpid": int(existing.get("ownerPpid") if same_owner and existing else ppid),
        "ownerPpidStart": int(existing.get("ownerPpidStart") if same_owner and existing else ppid_start),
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
) -> dict[str, Any]:
    target = target or "current"
    open_policy = open_policy or "reuse"
    created = False
    matched = "none"
    tab: dict[str, Any] | None = None
    resolved_owner = owner or session_owner_str()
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
        created_result = cdp.new_tab(port, new_url)
        if not created_result.get("ok"):
            return {"ok": False, "error": created_result.get("error") or "tab_open_failed"}
        tab = created_result.get("tab") if isinstance(created_result.get("tab"), dict) else {}
        hide_result = {"ok": True, "skipped": True, "reason": "deferred"}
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
            port=port,
        )
    except RuntimeError as exc:
        if created and tid:
            cdp.close_tab(port, tid)
        return {"ok": False, "error": str(exc).split(":", 1)[0], "detail": str(exc), "targetId": tid}
    owned_after = sync_owned_state(port, owner=resolved_owner)
    if created:
        hide_result = bridge.hide_managed_chrome_if_needed()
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
        "hideResult": locals().get("hide_result"),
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
        return {"ok": False, "error": "invalid_args", "removed": [], "closed": [], "ownedCount": len(read_owned_tabs(session_id))}
    before_owned = [str(tid) for tid in read_owned_tabs(session_id) if str(tid)]
    removed = remove_lease(
        lease_id=lease_id,
        target_id=target_id,
        owner=resolved_owner,
        purpose=purpose,
        port=port,
    )
    if not removed:
        return {
            "ok": False,
            "error": "target_lease_not_found",
            "removed": [],
            "closed": [],
            "ownedCount": len(before_owned),
        }
    close_ids = {str(item.get("targetId") or "") for item in removed if item.get("targetId")}
    closed: list[str] = []
    close_failed: list[str] = []
    live_before = live_tab_ids(port) if close else set()
    if close:
        for tid in sorted(close_ids):
            if tid and cdp.close_tab(port, tid):
                closed.append(tid)
                append_event("tab.close", {"targetId": tid, "reason": "lease_release"})
            elif tid in live_before:
                close_failed.append(tid)
    released_ids = close_ids - set(close_failed)
    remaining_leased = {
        str(item.get("targetId") or "") for item in read_leases().get("leases", []) if isinstance(item, dict)
    }
    protected = active_protected_target_ids(resolved_owner, port)
    owned = [
        tid
        for tid in sync_owned_state(port, owner=resolved_owner)
        if not (tid in released_ids and tid not in remaining_leased and tid not in protected)
    ]
    return {
        "ok": not close_failed,
        "removed": removed,
        "closed": closed,
        "closeFailed": close_failed,
        "ownedCount": len(owned),
    }
