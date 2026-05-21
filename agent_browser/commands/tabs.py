from __future__ import annotations

import argparse
from agent_browser import cdp
from agent_browser.config import BRIDGE_PORT, MAX_OWNED_TABS
from agent_browser.envelope import emit, make
from agent_browser.state import add_owned_tabs, append_event, read_owned_tabs, write_owned_tabs


def cmd_tabs_cleanup(args: argparse.Namespace) -> int:
    tabs = cdp.tabs(args.port); live_ids = {str(tab.get("id") or "") for tab in tabs if tab.get("id")}; page_tabs = [tab for tab in tabs if tab.get("type") == "page"]; page_ids = {str(tab.get("id") or "") for tab in page_tabs}; owned = set(read_owned_tabs()); stale_owned = sorted(tid for tid in owned if tid not in live_ids)
    to_close = []; duplicate_urls: set[str] = set(); seen_urls: set[str] = set(); phase = getattr(args, "phase", "manual"); include_blank = bool(getattr(args, "include_blank", True)); include_duplicates = bool(getattr(args, "include_duplicates", True)); max_tabs = int(getattr(args, "max_tabs", 0) or 0)
    if not max_tabs and phase in {"pre", "post"} and bool(getattr(args, "include_unowned", False)):
        max_tabs = MAX_OWNED_TABS
    page_index = {str(tab.get("id") or ""): index for index, tab in enumerate(page_tabs)}
    for tab in tabs:
        if tab.get("type") != "page":
            continue
        tid = str(tab.get("id") or ""); url = str(tab.get("url") or "")
        if args.url_pattern and args.url_pattern not in url: continue
        is_blank = url in ("about:blank", "chrome://newtab/"); close_blank = include_blank and phase in {"pre", "manual"} and is_blank and len(page_tabs) > 1
        close_duplicate = False
        if include_duplicates and url and not is_blank and url in seen_urls: close_duplicate = True; duplicate_urls.add(url)
        seen_urls.add(url); close_overflow = bool(max_tabs and page_index.get(tid, 0) >= max_tabs and (tid in owned or args.include_unowned))
        close_by_scope = bool(tid in owned or (args.include_unowned and (bool(args.url_pattern) or close_overflow)))
        if close_by_scope or close_blank or close_duplicate or close_overflow: to_close.append(tab)
    created_keepalive = None; close_page_ids = {str(t.get("id") or "") for t in to_close if t.get("type") == "page"}; would_close_all_pages = bool(page_ids) and page_ids <= close_page_ids; closed = 0
    if args.execute:
        if would_close_all_pages:
            created = cdp.new_tab(args.port, "about:blank"); created_keepalive = ((created.get("tab") or {}) if created.get("ok") else {}).get("id")
        for tab in to_close:
            if cdp.close_tab(args.port, tab.get("id", "")): closed += 1; append_event("tab.close", {"targetId": tab.get("id"), "url": tab.get("url")})
        closing_ids = {t.get("id") for t in to_close}; write_owned_tabs([tid for tid in owned if tid in live_ids and tid not in closing_ids])
    data = {"phase": phase, "mode": "execute" if args.execute else "dry-run", "owned_count": len(owned), "stale_owned_count": len(stale_owned), "stale_owned": stale_owned[:20], "duplicate_url_count": len(duplicate_urls), "would_close_count": len(to_close), "closed_count": closed, "total_tabs": len(tabs), "page_tabs": len(page_tabs), "would_close_all_pages": would_close_all_pages, "created_keepalive_tab": created_keepalive, "would_close": [{"id": t.get("id"), "url": t.get("url", "")[:160]} for t in to_close[:20]] if not args.execute else []}
    return emit(make(True, getattr(args, "command", "tabs-cleanup") or "tabs-cleanup", "tabs cleanup planned" if not args.execute else "tabs cleanup executed", data=data), compact=args.compact)


def cmd_list_tabs(args: argparse.Namespace) -> int:
    tabs = cdp.tabs(getattr(args, "port", BRIDGE_PORT)); compact_tabs = [{"id": tab.get("id"), "type": tab.get("type"), "title": tab.get("title"), "url": tab.get("url")} for tab in tabs]
    return emit(make(True, "list-tabs", "tabs listed", data={"count": len(tabs), "tabs": compact_tabs}), compact=args.compact)


def cmd_open_tab(args: argparse.Namespace) -> int:
    from agent_browser.commands.page import _prune_owned_tabs
    gc = _prune_owned_tabs(getattr(args, "port", BRIDGE_PORT)); result = cdp.new_tab(getattr(args, "port", BRIDGE_PORT), getattr(args, "url", "about:blank")); tab = result.get("tab") if isinstance(result, dict) else None
    if result.get("ok") and isinstance(tab, dict) and tab.get("id"):
        add_owned_tabs([tab["id"]]); append_event("tab.open", {"targetId": tab["id"], "url": getattr(args, "url", "about:blank")})
    result["tabGc"] = gc
    return emit(make(bool(result.get("ok")), "open-new-tab", "tab opened" if result.get("ok") else "tab open failed", data=result, failure=None if result.get("ok") else {"error_class": "tab_open_failed", "symptoms": [result.get("error", "")], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)


def cmd_close_tab(args: argparse.Namespace) -> int:
    ok = cdp.close_tab(getattr(args, "port", BRIDGE_PORT), getattr(args, "target_id", ""))
    if ok: append_event("tab.close", {"targetId": getattr(args, "target_id", "")})
    return emit(make(ok, "close-tab", "tab closed" if ok else "tab close failed", data={"targetId": getattr(args, "target_id", "")}, failure=None if ok else {"error_class": "tab_no_match", "symptoms": [getattr(args, "target_id", "")], "recovery": {"command": "agent-browser-cli list-tabs --compact"}}), compact=args.compact)
