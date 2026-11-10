"""Facade `look` command: snapshot the current page into refs via simphtml
(default), the legacy AX-tree refs (--a11y), or simplified DOM (--simplified)."""

from __future__ import annotations

import argparse
import time

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, format_refs, is_human_mode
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
        if is_human_mode(args):
            if not result.get("ok"):
                return emit_agent_error(result.get("error", "label look failed"))
            import json as _json
            try:
                data = _json.loads(result["result"]) if isinstance(result.get("result"), str) else result.get("result", {})
            except Exception:
                data = {"raw": result.get("result")}
            out = f"url: {data.get('url','')}\ntitle: {data.get('title','')}\n\n{data.get('text','')}"
            return emit_agent(out)
        return emit(make(result.get("ok", False), "look", "ok" if result.get("ok") else "failed", data=result), compact=True)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_human_mode(args):
            return emit_agent_error("no page open. Use: ab go <url>")
        return emit(make(False, "look", "no tab available", data=tab_result), compact=True)

    tab = tab_result["tab"]

    if a11y:
        return _look_a11y(args, port, tab)
    if simplified:
        return _look_simplified(args, port, tab)

    return _look_simphtml(args, port, tab)


def _look_simphtml(args: argparse.Namespace, port: int, tab: dict) -> int:
    from agent_browser.simphtml import simphtml_snapshot

    limit = int(getattr(args, "limit", 80) or 80)
    result = simphtml_snapshot(port, tab["id"], limit=limit)
    if not result.get("ok"):
        # Honest failure: surface the real error and point at the AX-tree fallback.
        if is_human_mode(args):
            return emit_agent_error(f"simphtml snapshot failed: {result.get('error', 'unknown')}. Try: ab look --a11y")
        return emit(make(False, "look", "simphtml snapshot failed", data=result), compact=True)

    snap = result["snapshot"]
    refs = snap.get("refs", [])
    write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()}, port=port)

    if is_human_mode(args):
        return emit_agent(format_refs(refs, url=snap.get("url", ""), title=snap.get("title", "")))
    return emit(
        make(
            True,
            "look",
            "page observed",
            data={"url": snap.get("url"), "title": snap.get("title"), "refs": refs, "counts": snap.get("counts")},
        ),
        compact=True,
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
        if is_human_mode(args):
            return emit_agent_error(result.get("error", "AX tree failed"))
        return emit(make(False, "look", "AX tree failed", data=result), compact=True)

    refs = result.get("refs", [])
    write_refs({"targetId": tab["id"], "refs": refs, "generated_at": time.time()}, port=port)

    if is_human_mode(args):
        lines = [f"[a11y] {result['ref_count']} refs ({result['interactive_count']} interactive)"]
        for ref in refs[:80]:
            role = ref.get("role", "")
            name = ref.get("name", "")
            r = ref.get("ref", "")
            marker = "*" if ref.get("interactive") else " "
            lines.append(f'{r}{marker} [{role}] "{name}"')
        return emit_agent("\n".join(lines))
    return emit(make(True, "look", "AX tree snapshot", data=result), compact=True)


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
        if is_human_mode(args):
            url_r = cdp.eval_tab(port, tab["id"], "location.href", timeout=5)
            page_url = (
                url_r.get("response", {}).get("result", {}).get("result", {}).get("value", "")
                if url_r.get("ok")
                else ""
            )
            header = f"[{page_url}] simplified ({reduction:.0%} reduced)"
            return emit_agent(f"{header}\n{simple[:8000]}")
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
            compact=True,
        )
    if is_human_mode(args):
        return emit_agent_error("failed to get page HTML")
    return emit(make(False, "look", "failed to get HTML"), compact=True)
