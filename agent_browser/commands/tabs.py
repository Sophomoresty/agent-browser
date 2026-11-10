from __future__ import annotations

import argparse
import time

from agent_browser import bridge, cdp
from agent_browser.config import BRIDGE_PORT, MAX_OWNED_TABS
from agent_browser.envelope import emit, make
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.state import (
    append_event,
    delete_session,
    legacy_target,
    list_sessions,
    mark_legacy_target_adopted,
    read_bindings,
    read_leases,
    read_owned_tabs,
    read_refs,
    touch_lease,
    write_refs,
)
from agent_browser.target_lifecycle import (
    current_session_lease,
    gc_orphan_leases,
    live_tab_ids,
    owned_view,
    register_target_lease,
    release_target,
    resolve_target,
    sync_owned_state,
    target_ownership,
)


def _tab_summary(tab: dict) -> dict:
    return {"id": tab.get("id"), "type": tab.get("type"), "title": tab.get("title"), "url": tab.get("url")}


def cmd_tabs_cleanup(args: argparse.Namespace) -> int:
    if bool(getattr(args, "dry_run", False)) and bool(getattr(args, "execute", False)):
        return emit(
            make(
                False,
                getattr(args, "command", "tabs-cleanup") or "tabs-cleanup",
                "invalid cleanup mode",
                data={"execute": True, "dryRun": True},
                failure={
                    "error_class": "invalid_args",
                    "symptoms": ["--dry-run and --execute are mutually exclusive"],
                    "recovery": {"command": "agent-browser-cli browser-hygiene --phase pre "},
                },
            ),
            compact=args.compact,
        )
    tabs = cdp.tabs(args.port)
    pages = [tab for tab in tabs if tab.get("type") == "page"]
    view = owned_view(args.port)
    owned = set(view["owned"])
    stale_owned = sorted(view["staleOwned"])
    leases = list(view["leases"])
    leases_by_target = {str(item.get("targetId") or ""): item for item in leases if isinstance(item, dict)}
    expired = set(view["expired"])
    protected = set(view["protected"])
    foreign_owned = set(view["foreignOwned"])
    sticky_target_id = str(read_refs(port=args.port).get("targetId") or "")
    active_id = (
        sticky_target_id
        if sticky_target_id and target_ownership(sticky_target_id, session_owner_str(), args.port).get("ok")
        else str((current_session_lease(args.port) or {}).get("targetId") or "")
    )
    bound_ids = {str(v.get("targetId") or "") for v in read_bindings().values() if isinstance(v, dict)}
    phase = getattr(args, "phase", "manual")
    max_tabs = int(getattr(args, "max_tabs", 0) or 0) or (MAX_OWNED_TABS if phase in {"pre", "post"} else 0)
    min_age = float(getattr(args, "min_agent_owned_age_seconds", 0.0) or 0.0)
    now = time.time()
    seen_urls: set[str] = set()
    to_close: list[dict] = []
    reasons: dict[str, list[str]] = {}

    def add_close(tab: dict, reason: str) -> None:
        tid = str(tab.get("id") or "")
        if not tid:
            return
        if tid in foreign_owned:
            return
        lease = leases_by_target.get(tid) or {}
        if str(lease.get("role") or "") == "primary":
            return
        if getattr(args, "keep_active", True) and tid == active_id:
            return
        if getattr(args, "keep_bound", True) and tid in bound_ids:
            return
        if tid in protected:
            return
        if tid in owned and min_age > 0:
            lease = next((item for item in leases if str(item.get("targetId") or "") == tid), {})
            created = float(lease.get("createdAt") or lease.get("updatedAt") or now)
            if now - created < min_age:
                return
        if tab not in to_close:
            to_close.append(tab)
        reasons.setdefault(tid, []).append(reason)

    for tab in pages:
        tid = str(tab.get("id") or "")
        url = str(tab.get("url") or "")
        if args.url_pattern and args.url_pattern not in url:
            continue
        is_blank = url in {"about:blank", "chrome://newtab/"}
        if bool(getattr(args, "include_blank", False)) and is_blank and tid in owned and len(pages) > 1:
            add_close(tab, "owned_blank")
        if bool(getattr(args, "include_duplicates", False)) and url and not is_blank:
            if url in seen_urls and tid in owned:
                add_close(tab, "owned_duplicate")
            seen_urls.add(url)
        elif url:
            seen_urls.add(url)
        if tid in expired:
            add_close(tab, "expired_lease")
        lease = leases_by_target.get(tid) or {}
        if phase == "post" and tid in owned and str(lease.get("policy") or "") == "temp":
            add_close(tab, "temp_lease")

    if max_tabs:
        owned_order = [tid for tid in read_owned_tabs() if tid in {str(p.get("id") or "") for p in pages}]
        close_needed = max(len(owned_order) - max_tabs, 0)
        for tid in owned_order:
            if close_needed <= 0:
                break
            tab = next((p for p in pages if str(p.get("id") or "") == tid), None)
            if tab is None:
                continue
            before = len(to_close)
            add_close(tab, "owned_overflow")
            if len(to_close) > before:
                close_needed -= 1

    if bool(getattr(args, "include_unowned", False)) and args.url_pattern:
        for tab in pages:
            tid = str(tab.get("id") or "")
            if tid not in owned and tid not in foreign_owned and args.url_pattern in str(tab.get("url") or ""):
                add_close(tab, "explicit_unowned_url_pattern")

    if bool(getattr(args, "prune_stale_ownership", False)) and args.execute:
        sync_owned_state(args.port)

    created_keepalive = None
    page_ids = {str(t.get("id") or "") for t in pages}
    close_ids = {str(t.get("id") or "") for t in to_close}
    would_close_all_pages = bool(page_ids) and page_ids <= close_ids
    closed = 0
    if args.execute:
        if would_close_all_pages:
            created = cdp.new_tab(args.port, "about:blank")
            created_keepalive = ((created.get("tab") or {}) if created.get("ok") else {}).get("id")
            bridge.hide_managed_chrome_if_needed()
        for tab in to_close:
            tid = str(tab.get("id") or "")
            if cdp.close_tab(args.port, tid):
                closed += 1
                release_target(target_id=tid, close=False, port=args.port)
                append_event(
                    "tab.close", {"targetId": tid, "url": tab.get("url"), "reason": ",".join(reasons.get(tid, []))}
                )
        sync_owned_state(args.port)

    data = {
        "phase": phase,
        "mode": "execute" if args.execute else "dry-run",
        "owned_count": len(owned),
        "lease_count": len(leases),
        "protected_count": len(protected),
        "expired_lease_count": len(expired),
        "stale_owned_count": len(stale_owned),
        "stale_owned": stale_owned[:20],
        "would_prune_stale_ownership": bool(getattr(args, "prune_stale_ownership", False)) and bool(stale_owned),
        "would_close_count": len(to_close),
        "closed_count": closed,
        "total_tabs": len(tabs),
        "page_tabs": len(pages),
        "maxOwnedTabs": max_tabs or None,
        "would_close_all_pages": would_close_all_pages,
        "created_keepalive_tab": created_keepalive,
        "would_close": [
            {"id": t.get("id"), "url": str(t.get("url", ""))[:160], "reasons": reasons.get(str(t.get("id") or ""), [])}
            for t in to_close[:30]
        ]
        if not args.execute
        else [],
    }
    return emit(
        make(
            True,
            getattr(args, "command", "tabs-cleanup") or "tabs-cleanup",
            "tabs cleanup planned" if not args.execute else "tabs cleanup executed",
            data=data,
        ),
        compact=args.compact,
    )


def cmd_list_tabs(args: argparse.Namespace) -> int:
    label = getattr(args, "label", None)
    if label and label in ("son", "union"):
        from agent_browser.label_route import label_tabs

        result = label_tabs(label)
        if not result.get("ok"):
            return emit(make(False, "list-tabs", result.get("error", "label tabs failed"), data=result), compact=args.compact)
        rows = result.get("result")
        tabs = rows if isinstance(rows, list) else []
        out = []
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            url = str(tab.get("url") or "")
            if url.startswith(("chrome://", "chrome-extension://", "devtools://")):
                continue
            out.append({
                "id": tab.get("id"),
                "title": (tab.get("title") or "")[:120],
                "url": url[:200],
                "active": bool(tab.get("active")),
            })
        out.sort(key=lambda t: not t["active"])
        return emit(
            make(True, "list-tabs", f"{len(out)} tab(s) for label '{label}'",
                 data={"count": len(out), "tabs": out}),
            compact=args.compact,
        )
    tabs = cdp.tabs(getattr(args, "port", BRIDGE_PORT))
    view = owned_view(getattr(args, "port", BRIDGE_PORT))
    owned = set(view["owned"])
    leases = {str(item.get("targetId") or ""): item for item in view["leases"] if isinstance(item, dict)}
    compact_tabs = []
    for tab in tabs:
        item = _tab_summary(tab)
        tid = str(tab.get("id") or "")
        item["owned"] = tid in owned
        if tid in leases:
            item["lease"] = {
                k: leases[tid].get(k)
                for k in (
                    "leaseId",
                    "owner",
                    "sessionId",
                    "port",
                    "purpose",
                    "role",
                    "policy",
                    "protected",
                    "ttlSec",
                )
            }
        compact_tabs.append(item)
    return emit(
        make(
            True, "list-tabs", "tabs listed", data={"count": len(tabs), "ownedCount": len(owned), "tabs": compact_tabs}
        ),
        compact=args.compact,
    )


def cmd_open_tab(args: argparse.Namespace) -> int:
    result = resolve_target(
        target=getattr(args, "url", "about:blank"),
        port=getattr(args, "port", BRIDGE_PORT),
        open_policy="new",
        owner=session_owner_str(),
        purpose="open-new-tab",
        role="secondary",
    )
    ok = bool(result.get("ok"))
    return emit(
        make(
            ok,
            "open-new-tab",
            "tab opened" if ok else "tab open failed",
            data=result,
            failure=None
            if ok
            else {
                "error_class": "tab_open_failed",
                "symptoms": [str(result.get("error") or "")],
                "recovery": {"command": "agent-browser-cli bridge-up "},
            },
        ),
        compact=args.compact,
    )


def cmd_close_tab(args: argparse.Namespace) -> int:
    target_id = getattr(args, "target_id", "")
    ownership = (
        target_ownership(target_id, session_owner_str(), getattr(args, "port", BRIDGE_PORT))
        if target_id
        else {"ok": False, "error": "invalid_args"}
    )
    if not ownership.get("ok"):
        return emit(
            make(
                False,
                "close-tab",
                "target is not owned by this session",
                data=ownership,
                failure={"error_class": ownership.get("error"), "symptoms": [target_id]},
            ),
            compact=args.compact,
        )
    ok = bool(target_id and cdp.close_tab(getattr(args, "port", BRIDGE_PORT), target_id))
    result = (
        release_target(
            target_id=target_id,
            close=False,
            port=getattr(args, "port", BRIDGE_PORT),
            owner=session_owner_str(),
        )
        if target_id
        else {"ok": False, "error": "invalid_args"}
    )
    if ok:
        append_event("tab.close", {"targetId": target_id})
    return emit(
        make(
            ok,
            "close-tab",
            "tab closed" if ok else "tab close failed",
            data={"targetId": target_id, **result},
            failure=None
            if ok
            else {
                "error_class": "tab_no_match",
                "symptoms": [target_id],
                "recovery": {"command": "agent-browser-cli list-tabs "},
            },
        ),
        compact=args.compact,
    )


def cmd_target(args: argparse.Namespace) -> int:
    action = getattr(args, "target_command", "resolve")
    if action == "resolve":
        result = resolve_target(
            target=getattr(args, "target", "current"),
            port=getattr(args, "port", BRIDGE_PORT),
            open_policy=getattr(args, "open_policy", "reuse"),
            owner=session_owner_str(),
            purpose=getattr(args, "purpose", "general"),
            role=getattr(args, "role", "secondary"),
            ttl_sec=float(getattr(args, "ttl_sec", 0) or 0),
            protected=bool(getattr(args, "protect", False)),
        )
        ok = bool(result.get("ok"))
        return emit(
            make(
                ok,
                "target.resolve",
                "target resolved" if ok else "target resolve failed",
                data=result,
                next_command=None if ok else "agent-browser-cli open-new-tab <url> ",
                failure=None
                if ok
                else {
                    "error_class": str(result.get("error") or "tab_no_match"),
                    "symptoms": [str(result.get("target") or "")],
                    "recovery": {"command": "agent-browser-cli list-tabs "},
                },
            ),
            compact=args.compact,
        )
    if action == "current":
        port = getattr(args, "port", BRIDGE_PORT)
        sticky_target_id = str(read_refs(port=port).get("targetId") or "")
        sticky = target_ownership(sticky_target_id, session_owner_str(), port) if sticky_target_id else {}
        lease = sticky.get("lease") if sticky.get("ok") else current_session_lease(port)
        if lease:
            lease = touch_lease(str(lease.get("leaseId") or ""), session_owner_str()) or lease
        target_id = str((lease or {}).get("targetId") or "")
        tab = next((item for item in cdp.tabs(port) if str(item.get("id") or "") == target_id), None)
        ok = bool(lease and tab)
        return emit(
            make(
                ok,
                "target.current",
                "current target resolved" if ok else "session has no live target lease",
                data={
                    "sessionId": str((lease or {}).get("sessionId") or ""),
                    "owner": session_owner_str(),
                    "target": _tab_summary(tab or {}),
                    "targetId": target_id,
                    "lease": lease,
                    "port": port,
                },
                failure=None if ok else {"error_class": "session_has_no_tab_lease", "symptoms": [session_owner_str()]},
            ),
            compact=args.compact,
        )
    if action == "verify":
        port = getattr(args, "port", BRIDGE_PORT)
        target_id = str(getattr(args, "target_id", "") or "")
        lease_id = str(getattr(args, "lease_id", "") or "")
        lease = next(
            (
                item
                for item in read_leases().get("leases", [])
                if isinstance(item, dict)
                and str(item.get("targetId") or "") == target_id
                and str(item.get("leaseId") or "") == lease_id
                and str(item.get("owner") or "") == session_owner_str()
                and int(item.get("port") or BRIDGE_PORT) == int(port)
            ),
            None,
        )
        if lease:
            lease = touch_lease(lease_id, session_owner_str()) or lease
        tab = next((item for item in cdp.tabs(port) if str(item.get("id") or "") == target_id), None)
        ok = bool(lease and tab)
        error = None if ok else "target_lease_verification_failed"
        return emit(
            make(
                ok,
                "target.verify",
                "target lease verified" if ok else "target lease verification failed",
                data={
                    "error": error,
                    "sessionId": str((lease or {}).get("sessionId") or ""),
                    "owner": session_owner_str(),
                    "target": _tab_summary(tab or {}),
                    "targetId": target_id,
                    "lease": lease or {},
                    "port": port,
                },
                failure=None
                if ok
                else {
                    "error_class": error,
                    "symptoms": [target_id, lease_id],
                    "recovery": {"command": "agent-browser-cli target current "},
                },
            ),
            compact=args.compact,
        )
    if action == "adopt":
        port = getattr(args, "port", BRIDGE_PORT)
        target_id = str(getattr(args, "target_id", "") or "")
        tab = next((item for item in cdp.tabs(port) if str(item.get("id") or "") == target_id), None)
        if not tab:
            result = {"ok": False, "error": "tab_no_match", "targetId": target_id}
        else:
            existing = next(
                (item for item in read_leases().get("leases", []) if str(item.get("targetId") or "") == target_id),
                None,
            )
            if existing and str(existing.get("owner") or "") != session_owner_str():
                result = {
                    "ok": False,
                    "error": "target_owned_by_other_session",
                    "targetId": target_id,
                    "actualOwner": existing.get("owner"),
                }
            else:
                role = str(getattr(args, "role", "secondary") or "secondary")
                try:
                    lease = register_target_lease(
                        tab,
                        owner=session_owner_str(),
                        purpose="adopt",
                        policy="explicit-adopt",
                        role=role,
                        port=port,
                    )
                except RuntimeError as exc:
                    result = {
                        "ok": False,
                        "error": str(exc).split(":", 1)[0],
                        "detail": str(exc),
                        "targetId": target_id,
                    }
                else:
                    if legacy_target(target_id):
                        mark_legacy_target_adopted(target_id)
                    write_refs(
                        {
                            "targetId": target_id,
                            "url": tab.get("url"),
                            "refs": [],
                            "generated_at": time.time(),
                            "source": "target-adopt",
                        },
                        port=port,
                    )
                    result = {"ok": True, "target": _tab_summary(tab), "targetId": target_id, "lease": lease}
        return emit(
            make(
                bool(result.get("ok")),
                "target.adopt",
                "target adopted" if result.get("ok") else "target adopt failed",
                data=result,
                failure=None if result.get("ok") else {"error_class": result.get("error"), "symptoms": [target_id]},
            ),
            compact=args.compact,
        )
    if action == "release":
        result = release_target(
            lease_id=getattr(args, "lease_id", None),
            target_id=getattr(args, "target_id", None),
            close=bool(getattr(args, "close", False)),
            port=getattr(args, "port", BRIDGE_PORT),
            owner=session_owner_str(),
        )
        ok = bool(result.get("ok"))
        return emit(
            make(
                ok,
                "target.release",
                "target lease released" if ok else "target lease release failed",
                data=result,
                failure=None
                if ok
                else {
                    "error_class": str(result.get("error") or "target_lease_not_found"),
                    "symptoms": [
                        str(getattr(args, "lease_id", "") or getattr(args, "target_id", "") or "missing target")
                    ],
                    "recovery": {"command": "agent-browser-cli list-tabs "},
                },
            ),
            compact=args.compact,
        )
    if action == "protect":
        tid = getattr(args, "target_id", "")
        tab = next(
            (item for item in cdp.tabs(getattr(args, "port", BRIDGE_PORT)) if str(item.get("id") or "") == tid), None
        )
        if not tab:
            return emit(
                make(
                    False,
                    "target.protect",
                    "target not found",
                    data={"targetId": tid},
                    failure={
                        "error_class": "tab_no_match",
                        "symptoms": [tid],
                        "recovery": {"command": "agent-browser-cli list-tabs "},
                    },
                ),
                compact=args.compact,
            )
        port = getattr(args, "port", BRIDGE_PORT)
        ownership = target_ownership(tid, session_owner_str(), port)
        lease = resolve_target(
            target=tid,
            port=port,
            open_policy="reuse",
            owner=session_owner_str(),
            purpose=getattr(args, "purpose", "protected"),
            ttl_sec=float(getattr(args, "ttl_sec", 0) or 0),
            protected=True,
            role=str((ownership.get("lease") or {}).get("role") or "secondary"),
        )
        return emit(make(bool(lease.get("ok")), "target.protect", "target protected", data=lease), compact=args.compact)
    if action == "session-list":
        port = getattr(args, "port", BRIDGE_PORT)
        live = live_tab_ids(port)
        leases = [item for item in read_leases().get("leases", []) if isinstance(item, dict)]
        sessions = list_sessions()
        for session in sessions:
            sid = str(session.get("session_id") or "")
            owned = [
                item
                for item in leases
                if str(item.get("sessionId") or "") == sid
                and int(item.get("port") or BRIDGE_PORT) == int(port)
            ]
            session["sessionId"] = sid
            session["liveTabs"] = sum(1 for item in owned if str(item.get("targetId") or "") in live)
        return emit(make(True, "target.session-list", f"{len(sessions)} sessions", data={"sessions": sessions}), compact=args.compact)
    if action == "session-destroy":
        return cmd_session(args)
    raise RuntimeError(action)


def cmd_session(args: argparse.Namespace) -> int:
    action = getattr(args, "session_command", "") or getattr(args, "target_command", "")
    port = getattr(args, "port", BRIDGE_PORT)
    if action == "current":
        args.target_command = "current"
        return cmd_target(args)
    if action == "list":
        args.target_command = "session-list"
        return cmd_target(args)
    if action == "gc":
        result = gc_orphan_leases(
            port,
            owner=None if bool(getattr(args, "all", False)) else session_owner_str(),
        )
        return emit(make(True, "session.gc", "session leases collected", data=result), compact=args.compact)
    if action in {"destroy", "session-destroy"}:
        target_session = str(getattr(args, "name", "") or "")
        target_owner = f"session-{target_session}"
        if target_owner == session_owner_str() and not bool(getattr(args, "force", False)):
            return emit(
                make(False, "session.destroy", "refusing to destroy current session without --force", data={"sessionId": target_session}),
                compact=args.compact,
            )
        leases = [
            item for item in read_leases().get("leases", [])
            if isinstance(item, dict) and str(item.get("owner") or "") == target_owner
        ]
        closed = [
            target_id
            for item in leases
            if (target_id := str(item.get("targetId") or ""))
            and cdp.close_tab(int(item.get("port") or port), target_id)
        ]
        delete_session(target_session)
        return emit(
            make(True, "session.destroy", f"destroyed session {target_session}", data={"sessionId": target_session, "closedTabs": closed, "leasesRemoved": len(leases)}),
            compact=args.compact,
        )
    return emit(make(False, "session", "unknown session command"), compact=args.compact)
