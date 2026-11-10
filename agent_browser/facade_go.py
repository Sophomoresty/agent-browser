"""Facade `go` command: open a URL, wait for ready, snapshot refs, optional do/wait."""

from __future__ import annotations

import argparse
import time
from typing import Any
from urllib.parse import urlparse

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, format_refs, is_human_mode
from agent_browser.auto_recover import ensure_tab
from agent_browser.commands.page import page_snapshot, wait_ready
from agent_browser.envelope import emit, make
from agent_browser.facade_common import _execute_wait
from agent_browser.facade_do import _execute_do_dispatch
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
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("go", route, args)
    port, label = route["port"], route.get("live_label")

    if label:
        from agent_browser.label_route import label_navigate
        result = label_navigate(label, url, prefer_tab=getattr(args, "tab", None), follow_active=bool(getattr(args, "active", False)))
        if is_human_mode(args):
            if not result.get("ok"):
                return emit_agent_error(result.get("error", "label navigate failed"))
            return emit_agent(f"navigated to {url}")
        return emit(make(result.get("ok", False), "go", "page loaded" if result.get("ok") else "failed", data=result), compact=True)

    allowed_hosts = {
        host
        for host in (
            part.strip().lower()
            for part in str(getattr(args, "allow_domains", "") or "").split(",")
        )
        if host
    }

    tab_result = ensure_tab(port, url=url, new_tab=bool(getattr(args, "new_tab", False)))
    if not tab_result["ok"]:
        if is_human_mode(args):
            return emit_agent_error(tab_result.get("error", "failed to open page"))
        return emit(make(False, "go", "failed to open page", data=tab_result), compact=True)

    tab = tab_result["tab"]
    ready = wait_ready(port, tab["id"], timeout=8.0, expected_url=url)
    navigation = _navigation_check(port, tab["id"], expected_url=url, allowed_hosts=allowed_hosts)

    snap = _snapshot_refs(port, tab["id"])
    refs = snap.get("refs", [])
    write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()}, port=port)

    # Golden path: --do and --wait
    do_action = getattr(args, "do", None)
    wait_cond = getattr(args, "wait_for", None)

    if not navigation.get("ok"):
        summary = _go_failure_summary(ready, navigation, None)
        if is_human_mode(args):
            return emit_agent_error(summary)
        return emit(
            make(
                False,
                "go",
                summary,
                data={
                    "targetId": tab["id"],
                    "url": snap.get("url"),
                    "title": snap.get("title"),
                    "refs": refs,
                    "counts": snap.get("counts"),
                    "lease": tab_result.get("lease"),
                    "tabSource": tab_result.get("source"),
                    "ready": ready,
                    "navigation": navigation,
                },
                failure={"error_class": "navigation_failed", "symptoms": [summary]},
            ),
            compact=True,
        )

    do_result: dict[str, Any] | None = None
    if do_action:
        do_result = _execute_do_dispatch(port, tab["id"], do_action, refs)
        # Surface the do result in BOTH output paths. Previously a do failure
        # was swallowed in envelope mode (the function fell through to a
        # blanket make(True, "go", ...) below), making the user/agent think
        # the click landed when it actually did not.
        if not do_result.get("ok") and is_human_mode(args):
            return emit_agent_error(do_result.get("error", "action failed"))
        if wait_cond:
            _execute_wait(port, tab["id"], wait_cond, timeout=10.0)
        snap = _snapshot_refs(port, tab["id"]) or snap
        refs = snap.get("refs", [])
        write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()}, port=port)
    elif wait_cond:
        _execute_wait(port, tab["id"], wait_cond, timeout=10.0)
        snap = _snapshot_refs(port, tab["id"]) or snap
        refs = snap.get("refs", [])

    nav_ok = bool(ready.get("ok")) and bool(navigation.get("ok"))
    overall_ok = nav_ok and (True if do_result is None else bool(do_result.get("ok")))
    summary = "page loaded" if overall_ok else _go_failure_summary(ready, navigation, do_result)
    if is_human_mode(args):
        if overall_ok:
            return emit_agent(format_refs(refs, url=snap.get("url", url), title=snap.get("title", "")))
        return emit_agent_error(summary)
    return emit(
            make(
                overall_ok,
                "go",
                summary,
                data={
                    "targetId": tab["id"],
                    "url": snap.get("url"),
                    "title": snap.get("title"),
                    "refs": refs,
                    "counts": snap.get("counts"),
                "lease": tab_result.get("lease"),
                "tabSource": tab_result.get("source"),
                "ready": ready,
                "navigation": navigation,
                **({"do": do_result} if do_result is not None else {}),
            },
            failure=None if overall_ok else {"error_class": "navigation_failed", "symptoms": [summary]},
        ),
        compact=True,
    )


def _navigation_check(
    port: int,
    target_id: str,
    *,
    expected_url: str | None = None,
    allowed_hosts: set[str] | None = None,
) -> dict[str, object]:
    expr = r"""
(() => {
  const nav = performance.getEntriesByType('navigation')[0] || null;
  return {
    url: location.href,
    title: document.title,
    readyState: document.readyState,
    responseStatus: nav && typeof nav.responseStatus === 'number' ? nav.responseStatus : null,
    navType: nav ? nav.type : null,
  };
})()
"""
    result = cdp.eval_tab(port, target_id, expr, timeout=5)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    if not isinstance(value, dict):
        return {"ok": False, "error": "navigation_probe_failed", "raw": result}
    actual = str(value.get("url") or "")
    nav_status = value.get("responseStatus")
    if actual.startswith("chrome-error://"):
        return {"ok": False, "error": "chrome_error_page", "url": actual, "details": value}
    if isinstance(nav_status, int) and nav_status >= 400:
        return {"ok": False, "error": f"http_{nav_status}", "url": actual, "details": value}
    if expected_url:
        exp = str(expected_url)
        exp_parsed = urlparse(exp)
        act_parsed = urlparse(actual)
        exp_host = exp_parsed.hostname or ""
        act_host = act_parsed.hostname or ""
        exp_scheme = exp_parsed.scheme
        act_scheme = act_parsed.scheme
        if exp_scheme in {"http", "https"} and act_scheme in {"http", "https"} and exp_host and act_host:
            if exp_host == act_host:
                return {"ok": True, "details": value}
            if _host_allowed(act_host, allowed_hosts):
                return {
                    "ok": True,
                    "details": {
                        **value,
                        "expectedUrl": exp,
                        "expectedHost": exp_host,
                        "actualHost": act_host,
                        "redirected": True,
                    },
                }
            return {"ok": False, "error": "url_host_mismatch", "expected": exp, "actual": actual, "details": value}
    return {"ok": True, "details": value}


def _host_allowed(host: str, allowed_hosts: set[str] | None) -> bool:
    if not allowed_hosts:
        return False
    host = host.lower().strip()
    return any(host == allowed or host.endswith("." + allowed) for allowed in allowed_hosts)


def _go_failure_summary(ready: dict[str, object], navigation: dict[str, object], do_result: dict[str, object] | None) -> str:
    if not bool(ready.get("ok")):
        return "page load timeout"
    if not bool(navigation.get("ok")):
        err = str(navigation.get("error") or "navigation failed")
        if err == "chrome_error_page":
            return "page load failed: chrome error page"
        return f"page load failed: {err}"
    if do_result is not None and not bool(do_result.get("ok")):
        return "page loaded but action failed"
    return "page loaded"
