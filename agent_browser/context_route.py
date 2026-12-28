"""Apply the same owner, browser generation and expiry checks before every page operation."""

from __future__ import annotations

import argparse
import sqlite3
import time
from contextlib import contextmanager, suppress

from agent_browser import auto_recover, bridge_reaper, browser_context, context_keeper, context_store, state
from agent_browser.config import BRIDGE_PORT, CHROME_PORT, IS_DARWIN, MAX_OWNED_TABS, SESSION_ID
from agent_browser.context_store import ContextError
from agent_browser.envelope import emit, fail, make
from agent_browser.facade_common import emit_route_failure, resolve_command_port
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.target_lifecycle import lease_for_target

PAGE_COMMANDS = {
    "go",
    "look",
    "do",
    "fetch",
    "eval",
    "wait",
    "screenshot",
    "browser-cdp-command",
    "task",
    "open-new-tab",
    "new-tab",
    "close-tab",
    "target",
    "session",
    "tabs",
    "list-tabs",
}


def _inspect(args: argparse.Namespace) -> None:
    """Reconcile inventory without renewing idle leases. Never infer ownership from a URL."""
    port = args.port
    leases = context_store.owned(port)
    targets, isolated = browser_context.inventory(port)
    ours = {}
    for row in leases:
        cid = row["context_id"]
        if cid not in isolated:
            context_store.forget(row)
            continue
        if row["error"] or time.time() - row["updated_at"] >= row["ttl_sec"]:
            browser_context.dispose(row, reason="idle" if not row["error"] else "retry")
            continue
        context_store.reconcile_pages(row, browser_context.pages(targets, cid))
        ours[cid] = {
            "contextId": cid,
            "ttlSec": int(row["ttl_sec"]),
            "remainingSec": max(0, int(row["ttl_sec"] - (time.time() - row["updated_at"]))),
            "status": row["error"] or "active",
        }
    if getattr(args, "target_command", None) == "adopt":
        target = targets.get(args.target_id)
        if not target or target["type"] != "page":
            raise ContextError("tab_no_match", targetId=args.target_id)
        # Explicit adopt is for shared pages. Disposable pages follow their context lease.
        if target.get("browserContextId") in isolated:
            raise ContextError("context_adoption_forbidden", targetId=args.target_id)
        return
    args.contexts = list(ours.values())
    args.visible_targets = {
        tid
        for tid, tab in targets.items()
        if tab["type"] == "page"
        and (tab.get("browserContextId") not in isolated or tab.get("browserContextId") in ours)
    }
    # /json/list can include service workers belonging to another context.
    # Filter the actual reply against this exact snapshot before returning it.
    auto_recover._adopt_owned_popups(port, snapshot=(targets, isolated))


def _select(args: argparse.Namespace) -> sqlite3.Row | None:
    port = args.port
    command = args.command
    context = getattr(args, "context", None)
    target = getattr(args, "tab", None) or getattr(args, "target_id", None)
    if command in {"tabs", "list-tabs"} or getattr(args, "target_command", None) == "adopt":
        _inspect(args)
        return None
    if command == "session" and args.session_command in {"close-context", "destroy"}:
        return None
    if command in {"session", "target"}:
        refs = state.read_refs(port=port)
        if refs.get("contextGone"):
            raise ContextError("context_gone", contextId=refs["contextGone"])
        target = refs.get("targetId")
        if not target:
            from agent_browser.target_lifecycle import current_session_lease

            target = (current_session_lease(port) or {}).get("targetId")
        if not target:
            return None
    if target:
        lease = lease_for_target(target, owner=session_owner_str(), port=port)
        if not lease:
            raise ContextError("target_lease_mismatch", targetId=target, port=port)
        context = lease.get("contextId")
        if not context:
            return None
    if context == "new":
        if port not in {BRIDGE_PORT, CHROME_PORT}:
            from agent_browser.instances import load_instances

            if not args.label or load_instances().get(args.label, {}).get("port") != port:
                raise ContextError("managed_context_required")
        if len(state.read_leases(owner=session_owner_str())["leases"]) >= MAX_OWNED_TABS:
            from agent_browser.target_lifecycle import gc_orphan_leases

            _inspect(args)
            gc = gc_orphan_leases(port, owner=session_owner_str())
            if not gc.get("ok"):
                raise ContextError(gc["error"])
            if len(state.read_leases(owner=session_owner_str())["leases"]) >= MAX_OWNED_TABS:
                raise ContextError("tab_capacity_exhausted", maxOwnedTabs=MAX_OWNED_TABS)
        result = auto_recover.ensure_bridge(port)
        if not result.get("ok"):
            raise ContextError(result.get("error", "bridge_not_ready"), port=port)
        return context_keeper.create(port, args.context_ttl or context_store.DEFAULT_TTL)
    if context == "default":
        return None
    if not context:
        if command not in {"go", "new-tab", "open-new-tab"}:
            lost = state.read_refs(port=port).get("contextGone")
            if lost:
                raise ContextError("context_gone", contextId=lost)
        if context_store.owned(port):
            raise ContextError("context_required", port=port, hint="pin --tab or use go --context default|new|ID")
        return None
    row = context_store.require(context, port)
    browser_context.check(row, target_id=target or "")
    return row


@contextmanager
def _guard(args: argparse.Namespace):
    """Protect named instances, including clients that selected their port directly."""
    from agent_browser import instances

    label = getattr(args, "label", None)
    named = label not in (None, "managed")
    if IS_DARWIN and (named or args.port >= instances.INSTANCE_PORT_BASE):
        entries = instances.load_instances()
        if not named:
            label = next((name for name, entry in entries.items() if entry.get("port") == args.port), None)
        if label:
            entry = entries.get(label)
            if not entry or entry.get("port") != args.port:
                raise ContextError("instance_not_running")
            observe = args.command in {"tabs", "list-tabs"} or (
                args.command in {"target", "session"} and getattr(args, args.command + "_command", None) == "current"
            )
            with bridge_reaper.command_guard(args.port, record=not observe):
                if instances.load_instances().get(label) != entry or (
                    entry.get("browser_id") and instances.running_port_for_label(label) != args.port
                ):
                    raise ContextError("instance_changed")
                if not observe and entry.get("browser_id"):
                    bridge_reaper.schedule_instances()
                yield
            return
    if named:
        yield
    else:
        with bridge_reaper.command_guard():
            yield


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "bridge-up":
        with bridge_reaper.command_guard():
            return int(args.func(args) or 0)
    if args.command not in PAGE_COMMANDS:
        return int(args.func(args) or 0)
    route = resolve_command_port(args)
    if not route["ok"]:
        return emit_route_failure(args.command, route, args)
    args.resolved_route = route
    if route.get("live_label"):
        if getattr(args, "context", None) or args.command in {"session", "task"}:
            return fail(args.command, "managed browser required", error_class="managed_context_required", exit_code=2)
        return int(args.func(args) or 0)
    args.port = route["port"]
    row = None
    try:
        with context_store.session_guard(SESSION_ID), _guard(args):
            row = _select(args)
            if row is None:
                return int(args.func(args) or 0)
            args.context_lease = row
            if args.command in {"session", "target"}:
                return int(args.func(args) or 0)
            context_store.refresh(row)
            try:
                return int(args.func(args) or 0)
            finally:
                # A long wait/download can exceed the idle TTL. Restart the idle
                # clock as it finishes, while the collector is still locked out.
                with suppress(sqlite3.Error):
                    context_store.refresh(row)
    except ContextError as exc:
        data = {"error": exc.code, "port": args.port, **exc.data}
        if row is not None:
            data["contextId"] = row["context_id"]
        return emit(
            make(
                False,
                args.command,
                exc.code,
                data=data,
                failure={
                    "stage": "context",
                    "error_class": exc.code,
                    "recovery": {"command": f"br tabs --port {args.port}"},
                },
            )
        )
