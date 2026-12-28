from __future__ import annotations

import argparse
import shlex
import time

from agent_browser import cdp
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, fail, make
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.state import (
    delete_session,
    legacy_target,
    mark_legacy_target_adopted,
    read_leases,
    read_refs,
    touch_lease,
    write_refs,
)
from agent_browser.target_lifecycle import (
    current_session_lease,
    lease_for_target,
    owned_view,
    register_target_lease,
    release_target,
    resolve_target,
    target_ownership,
)


def _tab_summary(tab: dict) -> dict:
    return {"id": tab.get("id"), "type": tab.get("type"), "title": tab.get("title"), "url": tab.get("url")}


def cmd_list_tabs(args: argparse.Namespace) -> int:
    label = getattr(args, "label", None)
    if label and label in ("son", "union"):
        from agent_browser.label_route import label_tabs

        result = label_tabs(label)
        if not result.get("ok"):
            return emit(make(False, "list-tabs", result.get("error", "label tabs failed"), data=result))
        rows = result.get("result")
        tabs = rows if isinstance(rows, list) else []
        out = []
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            url = str(tab.get("url") or "")
            if url.startswith(("chrome://", "chrome-extension://", "devtools://")):
                continue
            out.append(
                {
                    "id": tab.get("id"),
                    "title": (tab.get("title") or "")[:120],
                    "url": url[:200],
                    "active": bool(tab.get("active")),
                }
            )
        out.sort(key=lambda t: not t["active"])
        return emit(
            make(True, "list-tabs", f"{len(out)} tab(s) for label '{label}'", data={"count": len(out), "tabs": out}),
        )
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route["ok"]:
        return emit_route_failure("list-tabs", route, args)
    tabs = cdp.tab_snapshot(route["port"])
    if tabs is None:
        return fail("list-tabs", "tab list unavailable", error_class="tab_list_unavailable")
    if hasattr(args, "visible_targets"):
        tabs = [tab for tab in tabs if tab["id"] in args.visible_targets]
    view = owned_view(route["port"], tabs=tabs)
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
            if leases[tid].get("contextId"):
                item["lease"]["contextId"] = leases[tid]["contextId"]
        compact_tabs.append(item)
    return emit(
        make(
            True,
            "list-tabs",
            "tabs listed",
            data={
                "count": len(tabs),
                "ownedCount": len(owned),
                "tabs": compact_tabs,
                **({"contexts": args.contexts} if getattr(args, "contexts", None) else {}),
            },
        ),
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
                "recovery": {"command": "br bridge-up"},
            },
        ),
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
        )
    result = release_target(
        target_id=target_id,
        lease_id=ownership["lease"]["leaseId"],
        close=True,
        port=getattr(args, "port", BRIDGE_PORT),
        owner=session_owner_str(),
    )
    ok = bool(result.get("ok"))
    if ok and getattr(args, "context_lease", None) is not None:
        from agent_browser.browser_context import after_close
        from agent_browser.context_store import ContextError

        try:
            result["context"] = after_close(args.context_lease)
        except ContextError as exc:
            ok = False
            result.update(ok=False, error=exc.code, contextId=args.context_lease["context_id"])
    return emit(
        make(
            ok,
            "close-tab",
            "tab closed" if ok else "tab cleanup failed",
            data={"targetId": target_id, **result},
            failure=None
            if ok
            else {
                "error_class": result.get("error", "tab_cleanup_failed"),
                "symptoms": [target_id],
                "recovery": {"command": "br list-tabs"},
            },
        ),
    )


def cmd_target(args: argparse.Namespace) -> int:
    action = getattr(args, "target_command", "resolve")
    if action == "current":
        port = getattr(args, "port", BRIDGE_PORT)
        sticky_target_id = str(read_refs(port=port).get("targetId") or "")
        if sticky_target_id:
            sticky = target_ownership(sticky_target_id, session_owner_str(), port)
            if not sticky.get("ok"):
                return fail(
                    "target.current",
                    "sticky target is no longer owned",
                    data=sticky,
                    error_class=sticky.get("error") or "sticky_target_not_owned",
                )
            lease = sticky.get("lease")
        else:
            lease = current_session_lease(port)
        target_id = str((lease or {}).get("targetId") or "")
        if lease and not lease.get("contextId"):
            lease = touch_lease(str(lease.get("leaseId") or ""), session_owner_str())
            if not lease or lease.get("targetId") != target_id or int(lease.get("port") or BRIDGE_PORT) != port:
                return fail(
                    "target.current",
                    "target lease changed",
                    error_class="stale_target_lease",
                    data={"targetId": target_id, "port": port},
                )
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
                    "lease": {
                        k: v
                        for k, v in (lease or {}).items()
                        if k
                        in {
                            "leaseId",
                            "owner",
                            "sessionId",
                            "port",
                            "targetId",
                            "contextId",
                            "purpose",
                            "role",
                            "policy",
                            "protected",
                            "ttlSec",
                        }
                    },
                    "port": port,
                },
                failure=None if ok else {"error_class": "session_has_no_tab_lease", "symptoms": [session_owner_str()]},
            ),
        )
    if action == "adopt":
        port = getattr(args, "port", BRIDGE_PORT)
        target_id = str(getattr(args, "target_id", "") or "")
        tab = next((item for item in cdp.tabs(port) if str(item.get("id") or "") == target_id), None)
        if not tab:
            result = {"ok": False, "error": "tab_no_match", "targetId": target_id}
        else:
            existing = lease_for_target(target_id)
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
                        protected=True,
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
        )
    raise RuntimeError(action)


def cmd_session(args: argparse.Namespace) -> int:
    action = getattr(args, "session_command", "")
    port = getattr(args, "port", BRIDGE_PORT)
    if action == "current":
        args.target_command = "current"
        return cmd_target(args)
    from agent_browser import browser_context, context_store

    if action == "close-context":
        row = context_store.require(args.context_id, port)
        result = browser_context.dispose(row)
        return emit(make(True, "session.close-context", "temporary context disposed", data=result))
    if action == "destroy":
        target_session = str(getattr(args, "name", "") or "")
        target_owner = f"session-{target_session}"
        if target_owner != session_owner_str():
            return fail("session.destroy", "session owner mismatch", error_class="foreign_session")
        if not bool(getattr(args, "force", False)):
            return emit(
                make(
                    False,
                    "session.destroy",
                    "refusing to destroy current session without --force",
                    data={"sessionId": target_session},
                ),
            )
        from agent_browser import state_db

        user_leases = state_db.user_state(target_session).get("profiles", {})
        if any(user_leases.values()):
            cleanup = {
                pid: shlex.join(["br", "--session-id", target_session, "--user", "--profile", pid, "release", "--all"])
                for pid, tabs in user_leases.items()
                if tabs
            }
            return fail(
                "session.destroy",
                "release user Chrome leases before destroying this session",
                error_class="user_leases_pending",
                recovery=next(iter(cleanup.values())) if len(cleanup) == 1 else "br --user doctor",
                data={
                    "userTabs": {pid: list(tabs) for pid, tabs in user_leases.items() if tabs},
                    "cleanupByProfile": cleanup,
                },
            )
        leases = [
            item
            for item in read_leases(owner=target_owner).get("leases", [])
            if isinstance(item, dict) and str(item.get("owner") or "") == target_owner and not item.get("contextId")
        ]
        scopes = context_store.owned(session=target_session)
        if getattr(args, "scoped_destroy", False) and (
            any(item["port"] != port for item in leases) or any(row["port"] != port for row in scopes)
        ):
            return fail(
                "session.destroy",
                "session spans other ports",
                error_class="session_scope_mismatch",
                recovery=f"br tabs --port {port}",
            )
        closed: list[str] = []
        released: list[str] = []
        failed = []
        removed = 0
        disposed, pending = [], []
        for row in scopes:
            try:
                result = browser_context.dispose(row, reason="session_destroy")
            except context_store.ContextError as exc:
                pending.append({"contextId": row["context_id"], "port": row["port"], "error": exc.code})
                continue
            disposed.append(result["contextId"])
            closed.extend(result["closedTabs"])
            removed += result["leasesRemoved"]
        for item in leases:
            borrowed = item.get("purpose") == "adopt" or bool(item.get("protected"))
            result = release_target(
                lease_id=item["leaseId"],
                target_id=item["targetId"],
                owner=target_owner,
                port=int(item.get("port") or port),
                close=not borrowed,
            )
            if borrowed and result["ok"]:
                released.append(item["targetId"])
            closed.extend(result["closed"])
            removed += len(result["removed"])
            if not result["ok"]:
                failed.append({"targetId": item["targetId"], "error": result["error"]})
        data = {"sessionId": target_session, "closedTabs": closed, "leasesRemoved": removed}
        if released:
            data["releasedTabs"] = released
        if disposed:
            data["disposedContexts"] = disposed
        if pending:
            data["failedContexts"] = pending
        if failed or pending or not delete_session(target_session, if_empty=True):
            error = "session_cleanup_failed" if failed or pending else "session_changed"
            if failed:
                data["failedTargets"] = failed
            return emit(
                make(
                    False,
                    "session.destroy",
                    "session cleanup incomplete",
                    data=data,
                    failure={"error_class": error, "symptoms": [target_session]},
                )
            )
        return emit(make(True, "session.destroy", f"destroyed session {target_session}", data=data))
    return emit(make(False, "session", "unknown session command"))
