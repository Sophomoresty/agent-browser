"""Facade `go` command: open a URL, wait for ready, snapshot refs, optional do/wait."""

from __future__ import annotations

import argparse
import time

from agent_browser.agent_output import emit_agent, emit_agent_error, format_refs, is_agent_mode
from agent_browser.auto_recover import ensure_tab
from agent_browser.commands.page import page_snapshot, wait_ready
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, make
from agent_browser.facade_common import _execute_wait
from agent_browser.facade_do import _execute_do
from agent_browser.state import write_refs


def _snapshot_refs(port: int, target_id: str, limit: int = 80) -> dict:
    """Refs snapshot for go: simphtml first (same source as look/do), with a
    page_snapshot fallback so a simphtml failure still yields usable refs."""
    from agent_browser.simphtml import simphtml_snapshot

    result = simphtml_snapshot(port, target_id, limit=limit)
    if result.get("ok"):
        return result["snapshot"]
    filter_opts = {"interactive_only": True, "compact": True, "max_depth": 0, "selector": "", "include_urls": True}
    fallback = page_snapshot(port, target_id, mode="refs", limit=limit, filter_opts=filter_opts)
    return fallback.get("snapshot", {}) if fallback.get("ok") else {}


def cmd_go(args: argparse.Namespace) -> int:
    url = getattr(args, "url", "")
    port = getattr(args, "port", BRIDGE_PORT)

    tab_result = ensure_tab(port, url=url, reuse=getattr(args, "reuse", False))
    if not tab_result["ok"]:
        if is_agent_mode(args):
            return emit_agent_error(tab_result.get("error", "failed to open page"))
        return emit(make(False, "go", "failed to open page", data=tab_result), compact=True)

    tab = tab_result["tab"]
    wait_ready(port, tab["id"], timeout=8.0, expected_url=url)

    snap = _snapshot_refs(port, tab["id"])
    refs = snap.get("refs", [])
    write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()})

    # Golden path: --do and --wait
    do_action = getattr(args, "do", None)
    wait_cond = getattr(args, "wait_for", None)

    do_result: dict[str, Any] | None = None
    if do_action:
        do_result = _execute_do(port, tab["id"], do_action, refs)
        # Surface the do result in BOTH output paths. Previously a do failure
        # was swallowed in envelope mode (the function fell through to a
        # blanket make(True, "go", ...) below), making the user/agent think
        # the click landed when it actually did not.
        if not do_result.get("ok") and is_agent_mode(args):
            return emit_agent_error(do_result.get("error", "action failed"))
        if wait_cond:
            _execute_wait(port, tab["id"], wait_cond, timeout=10.0)
        snap = _snapshot_refs(port, tab["id"]) or snap
        refs = snap.get("refs", [])
        write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()})
    elif wait_cond:
        _execute_wait(port, tab["id"], wait_cond, timeout=10.0)
        snap = _snapshot_refs(port, tab["id"]) or snap
        refs = snap.get("refs", [])

    if is_agent_mode(args):
        return emit_agent(format_refs(refs, url=snap.get("url", url), title=snap.get("title", "")))

    overall_ok = True if do_result is None else bool(do_result.get("ok"))
    summary = "page loaded" if overall_ok else "page loaded but action failed"
    return emit(
        make(
            overall_ok,
            "go",
            summary,
            data={
                "url": snap.get("url"),
                "title": snap.get("title"),
                "refs": refs,
                "counts": snap.get("counts"),
                **({"do": do_result} if do_result is not None else {}),
            },
        ),
        compact=True,
    )
