from __future__ import annotations

import time
import uuid
from typing import Any
from urllib.parse import urlparse

from agent_browser import bridge, cdp
from agent_browser.config import BRIDGE_PORT, MAX_OWNED_TABS
from agent_browser.process_fingerprint import (
    fingerprint as ppid_fingerprint,
    session_owner_str,
    lease_is_alive,
)
from agent_browser.state import (
    _read_leases_unlocked,
    _write_leases_unlocked,
    add_owned_tabs,
    append_event,
    lease_file_lock,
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


def active_tab(port: int = BRIDGE_PORT) -> dict[str, Any] | None:
    pages = page_tabs(port)
    return pages[0] if pages else None


def _is_ppid_owner(owner: str) -> bool:
    return str(owner or "").startswith("ppid-")


def _owned_lived_target_ids(port: int, owner: str) -> set[str]:
    live = live_tab_ids(port)
    ids: set[str] = set()
    if not owner:
        return ids
    for item in read_leases().get("leases", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("owner") or "") != owner:
            continue
        tid = str(item.get("targetId") or "")
        if tid and tid in live:
            ids.add(tid)
    return ids


def matching_tab(port: int, target: str, owner: str | None = None) -> dict[str, Any] | None:
    if not target or target in {"current", "about:blank"}:
        if owner:
            own = _owned_lived_target_ids(port, owner)
            if own:
                tabs = page_tabs(port)
                for tab in tabs:
                    if tab_id(tab) in own:
                        return tab
            return None
        return active_tab(port)
    allowed_ids = _owned_lived_target_ids(port, owner) if owner else set()
    if owner and not allowed_ids:
        return None
    for tab in page_tabs(port):
        if allowed_ids and tab_id(tab) not in allowed_ids:
            continue
        if tab_id(tab) == target:
            return tab
    for tab in page_tabs(port):
        if allowed_ids and tab_id(tab) not in allowed_ids:
            continue
        if urls_match(target, str(tab.get("url") or "")):
            return tab
    return None


def lease_for_target(target_id: str, purpose: str | None = None) -> dict[str, Any] | None:
    for item in read_leases().get("leases", []):
        if not isinstance(item, dict) or str(item.get("targetId") or "") != target_id:
            continue
        if purpose and str(item.get("purpose") or "") != purpose:
            continue
        return item


def gc_dead_ppid_leases(port: int = BRIDGE_PORT) -> dict[str, Any]:
    """Close tabs whose owning conversation process is gone, drop their leases.

    Called from ensure_tab so each ab invocation cleans up after exited
    conversations before doing anything else. Protected leases are skipped."""
    closed: list[str] = []
    dropped: list[str] = []
    live_ids = live_tab_ids(port)
    for item in list(read_leases().get("leases", [])):
        if not isinstance(item, dict):
            continue
        if item.get("protected"):
            continue
        tid = str(item.get("targetId") or "")
        lease_id = str(item.get("leaseId") or "")
        owner = str(item.get("owner") or "")
        if tid and tid not in live_ids:
            remove_lease(lease_id=lease_id or None, target_id=tid or None)
            dropped.append(lease_id or tid)
            continue
        if not _is_ppid_owner(owner):
            continue
        if lease_is_alive(item):
            continue
        if tid and tid in live_ids:
            if cdp.close_tab(port, tid):
                closed.append(tid)
                append_event("tab.close", {"targetId": tid, "reason": "ppid_dead"})
        remove_lease(lease_id=lease_id or None, target_id=tid or None)
        dropped.append(lease_id or tid)
    if closed:
        write_owned_tabs([tid for tid in read_owned_tabs() if tid not in set(closed)])
    return {"closedTabs": closed, "droppedLeases": dropped}


def current_ppid_lease(port: int = BRIDGE_PORT) -> dict[str, Any] | None:
    """Most-recently-updated lease owned by the current ppid whose tab is alive."""
    me = session_owner_str()
    candidates = [
        item
        for item in read_leases().get("leases", [])
        if isinstance(item, dict) and str(item.get("owner") or "") == me
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda x: float(x.get("updatedAt") or 0), reverse=True)
    live_ids = live_tab_ids(port)
    for item in candidates:
        if str(item.get("targetId") or "") in live_ids:
            return item
    return None


def active_protected_target_ids() -> set[str]:
    expired, protected = lease_expiry_and_protection(prune_expired=True)
    return protected


def expired_lease_target_ids() -> set[str]:
    expired, protected = lease_expiry_and_protection(prune_expired=True)
    return expired


def lease_expiry_and_protection(*, prune_expired: bool = True) -> tuple[set[str], set[str]]:
    now = now_ts()
    expired: set[str] = set()
    protected: set[str] = set()
    kept: list[dict[str, Any]] = []
    changed = False
    with lease_file_lock():
        for item in _read_leases_unlocked().get("leases", []):
            if not isinstance(item, dict):
                changed = True
                continue
            ttl = float(item.get("ttlSec") or 0)
            created = float(item.get("createdAt") or item.get("updatedAt") or 0)
            if ttl > 0 and created > 0 and now - created > ttl:
                tid = str(item.get("targetId") or "")
                if tid:
                    expired.add(tid)
                changed = True
                continue
            kept.append(item)
            tid = str(item.get("targetId") or "")
            owner = str(item.get("owner") or "")
            if tid and (item.get("protected") or not _is_ppid_owner(owner)):
                protected.add(tid)
        if changed and prune_expired:
            _write_leases_unlocked({"leases": kept})
    return expired, protected


def owned_view(port: int = BRIDGE_PORT) -> dict[str, Any]:
    live = live_tab_ids(port)
    raw_owned = [str(tid) for tid in read_owned_tabs() if str(tid)]
    leases = [item for item in read_leases().get("leases", []) if isinstance(item, dict)]
    lease_owned = [str(item.get("targetId") or "") for item in leases if str(item.get("targetId") or "") in live]
    owned = list(dict.fromkeys([*[tid for tid in raw_owned if tid in live], *lease_owned]))
    expired, protected = lease_expiry_and_protection(prune_expired=False)
    return {
        "live": live,
        "rawOwned": raw_owned,
        "owned": owned,
        "staleOwned": [tid for tid in raw_owned if tid not in live],
        "leases": leases,
        "expired": expired,
        "protected": protected,
    }


def sync_owned_state(port: int = BRIDGE_PORT) -> list[str]:
    live = live_tab_ids(port)
    owned = [tid for tid in read_owned_tabs() if tid in live]
    lease_owned = [
        str(item.get("targetId") or "")
        for item in read_leases().get("leases", [])
        if isinstance(item, dict) and item.get("targetId") in live
    ]
    merged = list(dict.fromkeys([*owned, *lease_owned]))
    write_owned_tabs(merged)
    return merged


def prune_owned_tabs(
    port: int = BRIDGE_PORT, *, max_owned: int = MAX_OWNED_TABS, reserve_slots: int = 0
) -> dict[str, Any]:
    owned = sync_owned_state(port)
    protected = active_protected_target_ids()
    target_limit = max(int(max_owned) - max(int(reserve_slots), 0), 0)
    closable = [tid for tid in owned if tid not in protected]
    overflow = max(len(owned) - target_limit, 0)
    closed: list[str] = []
    for tid in closable[:overflow]:
        if cdp.close_tab(port, tid):
            closed.append(tid)
            remove_lease(target_id=tid)
            append_event("tab.close", {"targetId": tid, "reason": "owned_gc"})
    final_owned = [tid for tid in sync_owned_state(port) if tid not in closed]
    write_owned_tabs(final_owned)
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
    protected = active_protected_target_ids() | set(exclude or set())
    overflow = max(len(owned) - int(max_owned), 0)
    closed: list[str] = []
    for tid in [item for item in owned if item not in protected][:overflow]:
        if cdp.close_tab(port, tid):
            closed.append(tid)
            remove_lease(target_id=tid)
            append_event("tab.close", {"targetId": tid, "reason": "owned_gc"})
    final_owned = [tid for tid in sync_owned_state(port) if tid not in set(closed)]
    write_owned_tabs(final_owned)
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
) -> dict[str, Any]:
    tid = tab_id(target)
    existing = lease_for_target(tid, purpose)
    ppid, ppid_start = ppid_fingerprint()
    resolved_owner = owner or session_owner_str()
    same_owner = bool(existing) and str(existing.get("owner") or "") == resolved_owner
    lease = {
        "leaseId": str(existing.get("leaseId") if existing else uuid.uuid4().hex),
        "targetId": tid,
        "owner": resolved_owner,
        "ownerPpid": int(existing.get("ownerPpid") if same_owner and existing else ppid),
        "ownerPpidStart": int(existing.get("ownerPpidStart") if same_owner and existing else ppid_start),
        "purpose": purpose or "general",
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
        add_owned_tabs([tid])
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
) -> dict[str, Any]:
    target = target or "current"
    open_policy = open_policy or "reuse"
    created = False
    matched = "none"
    tab: dict[str, Any] | None = None
    if open_policy in {"reuse", "reuse-or-new"}:
        tab = matching_tab(port, target, owner=owner)
        matched = "existing" if tab else "none"
    if tab is None and open_policy in {"new", "reuse-or-new", "temp"}:
        gc = prune_owned_tabs(port, max_owned=MAX_OWNED_TABS, reserve_slots=1)
        new_url = target if target and target not in {"current"} else "about:blank"
        created_result = cdp.new_tab(port, new_url)
        if not created_result.get("ok"):
            return {"ok": False, "error": created_result.get("error") or "tab_open_failed", "tabGc": gc}
        tab = created_result.get("tab") if isinstance(created_result.get("tab"), dict) else {}
        hide_result = {"ok": True, "skipped": True, "reason": "deferred"}
        created = True
        matched = "created"
    if tab is None:
        return {"ok": False, "error": "tab_no_match", "target": target, "openPolicy": open_policy}
    tid = tab_id(tab)
    lease = register_target_lease(
        tab, owner=owner, purpose=purpose, policy=open_policy, ttl_sec=ttl_sec, protected=protected
    )
    post_gc = enforce_owned_limit(port, max_owned=MAX_OWNED_TABS, exclude={tid} if tid else set())
    if created:
        hide_result = bridge.hide_managed_chrome_if_needed()
    return {
        "ok": True,
        "target": {k: tab.get(k) for k in ("id", "type", "title", "url")},
        "targetId": tab_id(tab),
        "lease": lease,
        "created": created,
        "matched": matched,
        "tabGc": post_gc,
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
    if not lease_id and not target_id:
        return {"ok": False, "error": "invalid_args", "removed": [], "closed": [], "ownedCount": len(read_owned_tabs())}
    before_owned = [str(tid) for tid in read_owned_tabs() if str(tid)]
    matched_owned = bool(target_id and str(target_id) in before_owned)
    removed = remove_lease(lease_id=lease_id, target_id=target_id, owner=owner, purpose=purpose)
    if not removed and not matched_owned:
        return {
            "ok": False,
            "error": "target_lease_not_found",
            "removed": [],
            "closed": [],
            "ownedCount": len(before_owned),
        }
    close_ids = {str(item.get("targetId") or "") for item in removed if item.get("targetId")}
    if matched_owned and target_id:
        close_ids.add(str(target_id))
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
    released_ids = (close_ids - set(close_failed)) | ({str(target_id)} if matched_owned and target_id else set())
    remaining_leased = {
        str(item.get("targetId") or "") for item in read_leases().get("leases", []) if isinstance(item, dict)
    }
    protected = active_protected_target_ids()
    owned = [
        tid
        for tid in sync_owned_state(port)
        if not (tid in released_ids and tid not in remaining_leased and tid not in protected)
    ]
    write_owned_tabs(owned)
    return {
        "ok": not close_failed,
        "removed": removed,
        "closed": closed,
        "closeFailed": close_failed,
        "ownedCount": len(owned),
    }
