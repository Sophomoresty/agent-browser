"""Scoped interactive snapshots and read-only page views."""

from __future__ import annotations

import argparse
import time

from agent_browser.auto_recover import ensure_tab
from agent_browser.envelope import emit, make
from agent_browser.state import read_refs, write_refs


def cmd_look(args: argparse.Namespace) -> int:
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("look", route, args)
    port, label = route["port"], route.get("live_label")
    a11y = getattr(args, "a11y", False)

    if label:
        from agent_browser.label_route import label_eval

        js = "JSON.stringify({url:location.href,title:document.title,text:(document.body&&document.body.innerText||'').slice(0,3000)})"
        result = label_eval(
            label,
            js,
            timeout=10.0,
            prefer_tab=getattr(args, "tab", None),
            follow_active=bool(getattr(args, "active", False)),
        )
        return emit(make(result.get("ok", False), "look", "ok" if result.get("ok") else "failed", data=result))

    pinned = getattr(args, "tab", None)
    tab_result = ensure_tab(port, target_id=pinned) if pinned else ensure_tab(port)
    if not tab_result["ok"]:
        return emit(make(False, "look", "no tab available", data=tab_result))

    tab = tab_result["tab"]

    if a11y:
        return _look_a11y(args, port, tab)

    return _look_simphtml(args, port, tab)


def snapshot_state(target: str, snap: dict, limit: int, selector: str = "") -> dict:
    return {
        "targetId": target,
        "url": snap.get("url", ""),
        "refs": snap.get("refs", []),
        "documentId": snap.get("documentId", ""),
        "snapshotId": snap.get("snapshotId", ""),
        "limit": limit,
        "selector": selector,
        "generated_at": time.time(),
    }


def _delta(previous: dict, state: dict) -> dict:
    """Only compare two observations of exactly the same page and slice."""
    if not previous.get("documentId"):
        return {"mode": "full", "reset": "no_baseline"}
    for key in ("targetId", "documentId", "url", "selector", "limit"):
        if previous.get(key) != state[key]:
            return {"mode": "full", "reset": key}
    old = {r["ref"]: r for r in previous["refs"]}
    changed = []
    for item in state["refs"]:
        prior = old.pop(item["ref"], None)
        if prior != item:
            changed.append(item)
    return {"mode": "diff", "refs": changed, "removed": list(old)}


def _look_simphtml(args: argparse.Namespace, port: int, tab: dict) -> int:
    from agent_browser.simphtml import SIMPHTML_TIMEOUT, _eval_simphtml, simphtml_snapshot

    limit = int(getattr(args, "limit", 80) or 80)
    selector = getattr(args, "selector", "") or ""
    diff = getattr(args, "diff", False)
    target = tab["id"]
    view = "text" if getattr(args, "text", False) else "html" if getattr(args, "simplified", False) else ""
    previous = read_refs(port=port) if diff else {}
    if view:
        options = {"view": view, "limit": limit, "selector": selector}
        result = _eval_simphtml(port, target, options, timeout=SIMPHTML_TIMEOUT)
    else:
        result = simphtml_snapshot(port, target, limit=limit, refs_only=True, selector=selector)
    if not result.get("ok"):
        error = result.get("error") or "snapshot_failed"
        matches = result.get("snapshot", {}).get("matches")
        data = {"targetId": target, **({"matches": matches} if matches is not None else {})}
        if not view:
            write_refs(snapshot_state(target, {}, limit, selector), port=port)
        return emit(
            make(False, "look", "snapshot failed", data=data, failure={"stage": "snapshot", "error_class": error})
        )

    snap = result["snapshot"]
    if view:
        data = {"targetId": target, "url": snap["url"], "title": snap["title"]}
        if view == "text":
            data.update(text=snap["text"], truncated=snap["truncated"])
        else:
            from agent_browser.simplify import estimate_token_reduction, simplify_html

            raw = snap["html"]
            simple = simplify_html(raw)
            data.update(
                simplified=simple[:limit],
                truncated=len(simple) > limit,
                reduction=f"{estimate_token_reduction(raw, simple):.0%}",
                original_chars=len(raw),
                simplified_chars=len(simple),
            )
        return emit(make(True, "look", "page content", data=data))

    state = snapshot_state(target, snap, limit, selector)
    data = {"targetId": target, **{key: snap[key] for key in ("url", "title", "refs", "counts")}}
    if snap.get("truncated"):
        data["truncated"] = True
    if diff:
        data.update(_delta(previous, state))
        data["counts"] = {"refs": len(state["refs"]), "returned": len(data["refs"])}
    write_refs(state, port=port)
    return emit(make(True, "look", "page observed", data=data))


def _look_a11y(args: argparse.Namespace, port: int, tab: dict) -> int:
    from agent_browser.ax_tree import get_ax_snapshot

    result = get_ax_snapshot(
        tab["id"],
        chrome_port=port,
        interactive_only=not getattr(args, "all", False),
        max_depth=int(getattr(args, "depth", 0) or 0),
        limit=args.limit,
    )
    if not result.get("ok"):
        return emit(make(False, "look", "AX tree failed", data=result))

    result.update(targetId=tab["id"], readOnly=True)
    write_refs(snapshot_state(tab["id"], {}, args.limit), port=port)
    return emit(make(True, "look", "AX tree snapshot", data=result))
