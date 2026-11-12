"""Facade network command: page-context `fetch`."""

from __future__ import annotations

import argparse
import json

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, format_fetch_result, is_human_mode
from agent_browser.auto_recover import ensure_tab
from agent_browser.envelope import emit, make
from agent_browser.facade_common import emit_route_failure, resolve_command_port


def cmd_fetch(args: argparse.Namespace) -> int:
    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("fetch", route, args)
    fetch_url = getattr(args, "url", "") or ""
    max_chars = int(getattr(args, "max_chars", 20000) or 20000)
    expr = (
        f"fetch({json.dumps(fetch_url)}, {{credentials:'include'}})"
        f".then(async r => ({{ok:r.ok,status:r.status,url:r.url,"
        f"headers:Object.fromEntries(r.headers.entries()),"
        f"text:(await r.text()).slice(0,{max_chars})}}))"
    )
    if route.get("live_label"):
        from agent_browser.label_route import label_eval

        result = label_eval(route["live_label"], expr, timeout=20.0, prefer_tab=getattr(args, "tab", None), follow_active=bool(getattr(args, "active", False)))
        value = result.get("result") if result.get("ok") else None
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        if is_human_mode(args):
            if not result.get("ok"):
                return emit_agent_error(result.get("error", "label fetch failed"))
            return emit_agent(format_fetch_result(value))
        ok = isinstance(value, dict) and value.get("ok")
        return emit(
            make(ok, "fetch", "fetch done" if ok else "fetch failed", data={"url": fetch_url, "response": value}),
            compact=True,
        )

    port = route["port"]

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        scratch = ensure_tab(port, url="about:blank", reuse=False)
        if not scratch.get("ok"):
            if is_human_mode(args):
                return emit_agent_error("no page open for fetch context. Use: ab go <url>")
            return emit(make(False, "fetch", "no tab available", data=tab_result), compact=True)
        tab_result = scratch

    tab = tab_result["tab"]
    result = cdp.eval_tab(port, tab["id"], expr, timeout=20)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None

    if is_human_mode(args):
        return emit_agent(format_fetch_result(value))
    ok = isinstance(value, dict) and value.get("ok")
    return emit(
        make(ok, "fetch", "fetch done" if ok else "fetch failed", data={"url": fetch_url, "response": value}),
        compact=True,
    )
