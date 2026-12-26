"""Facade `look` command: snapshot the current page into refs via simphtml
(default), the legacy AX-tree refs (--a11y), or simplified DOM (--simplified)."""

from __future__ import annotations

import argparse
import time

from agent_browser import cdp
from agent_browser.auto_recover import ensure_tab
from agent_browser.envelope import emit, make
from agent_browser.state import write_refs


def cmd_look(args: argparse.Namespace) -> int:
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("look", route, args)
    port, label = route["port"], route.get("live_label")
    simplified = getattr(args, "simplified", False)
    a11y = getattr(args, "a11y", False)

    if label:
        from agent_browser.label_route import label_eval
        js = "JSON.stringify({url:location.href,title:document.title,text:(document.body&&document.body.innerText||'').slice(0,3000)})"
        result = label_eval(label, js, timeout=10.0, prefer_tab=getattr(args, "tab", None), follow_active=bool(getattr(args, "active", False)))
        return emit(make(result.get("ok", False), "look", "ok" if result.get("ok") else "failed", data=result))

    pinned = getattr(args, "tab", None)
    tab_result = ensure_tab(port, target_id=pinned) if pinned else ensure_tab(port)
    if not tab_result["ok"]:
        return emit(make(False, "look", "no tab available", data=tab_result))

    tab = tab_result["tab"]

    if a11y:
        return _look_a11y(args, port, tab)
    if simplified:
        return _look_simplified(args, port, tab)

    return _look_simphtml(args, port, tab)


def _look_simphtml(args: argparse.Namespace, port: int, tab: dict) -> int:
    from agent_browser.simphtml import simphtml_snapshot

    limit = int(getattr(args, "limit", 80) or 80)
    result = simphtml_snapshot(port, tab["id"], limit=limit, refs_only=True)
    if not result.get("ok"):
        # Honest failure: surface the real error and point at the AX-tree fallback.
        return emit(make(False, "look", "simphtml snapshot failed", data=result))

    snap = result["snapshot"]
    refs = snap.get("refs", [])
    write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()}, port=port)

    return emit(
        make(
            True,
            "look",
            "page observed",
            data={"targetId": tab["id"], "url": snap.get("url"), "title": snap.get("title"), "refs": refs, "counts": snap.get("counts")},
        ),
    )


def _look_a11y(args: argparse.Namespace, port: int, tab: dict) -> int:
    from agent_browser.ax_tree import get_ax_snapshot

    result = get_ax_snapshot(
        tab["id"],
        chrome_port=port,
        interactive_only=not getattr(args, "all", False),
        max_depth=int(getattr(args, "depth", 0) or 0),
    )
    if not result.get("ok"):
        return emit(make(False, "look", "AX tree failed", data=result))

    refs = result.get("refs", [])
    write_refs({"targetId": tab["id"], "refs": refs, "generated_at": time.time()}, port=port)

    return emit(make(True, "look", "AX tree snapshot", data=result))


def _look_simplified(args: argparse.Namespace, port: int, tab: dict) -> int:
    html_result = cdp.eval_tab(port, tab["id"], "document.documentElement.outerHTML", timeout=10)
    raw_html = (
        html_result.get("response", {}).get("result", {}).get("result", {}).get("value", "")
        if html_result.get("ok")
        else ""
    )
    if raw_html:
        from agent_browser.simplify import estimate_token_reduction, simplify_html

        simple = simplify_html(raw_html)
        reduction = estimate_token_reduction(raw_html, simple)
        return emit(
            make(
                True,
                "look",
                "simplified DOM",
                data={
                    "simplified": simple[:12000],
                    "reduction": f"{reduction:.0%}",
                    "original_chars": len(raw_html),
                    "simplified_chars": len(simple),
                },
            ),
        )
    return emit(make(False, "look", "failed to get HTML"))
