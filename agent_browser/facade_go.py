"""Facade `go` command: open a URL, wait for ready, snapshot refs, optional do/wait."""

from __future__ import annotations

import argparse
from urllib.parse import urlparse

from agent_browser import cdp
from agent_browser.auto_recover import ensure_tab
from agent_browser.commands.page import wait_ready
from agent_browser.envelope import emit, fail, make
from agent_browser.facade_common import _execute_wait
from agent_browser.facade_do import _binding_error, _execute_do_dispatch
from agent_browser.facade_look import snapshot_state
from agent_browser.state import write_refs


def _snapshot_refs(port: int, target_id: str, limit: int = 80) -> dict:
    from agent_browser.simphtml import simphtml_snapshot

    result = simphtml_snapshot(port, target_id, limit=limit, refs_only=True)
    return result["snapshot"] if result.get("ok") else {}


def cmd_go(args: argparse.Namespace) -> int:
    url = getattr(args, "url", "")
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("go", route, args)
    port, label = route["port"], route.get("live_label")

    if label:
        if (
            getattr(args, "new_tab", False)
            or getattr(args, "do", None) is not None
            or getattr(args, "wait_for", None) is not None
        ):
            return fail(
                "go",
                "live navigation does not support --new-tab, --do or --wait",
                error_class="invalid_args",
                exit_code=2,
            )
        from agent_browser.label_route import label_navigate

        result = label_navigate(
            label, url, prefer_tab=getattr(args, "tab", None), follow_active=bool(getattr(args, "active", False))
        )
        return emit(make(result.get("ok", False), "go", "page loaded" if result.get("ok") else "failed", data=result))

    allowed_hosts = {
        host
        for host in (part.strip().lower() for part in str(getattr(args, "allow_domains", "") or "").split(","))
        if host
    }

    pin = {"target_id": args.tab} if getattr(args, "tab", None) else {}
    context = getattr(args, "context_lease", None)
    if context is not None and not pin:
        pin["context_id"] = context["context_id"]
    tab_result = ensure_tab(port, url=url, new_tab=bool(getattr(args, "new_tab", False)), **pin)
    if not tab_result["ok"]:
        if context is not None:
            from agent_browser.browser_context import after_close

            tab_result["contextId"] = context["context_id"]
            if getattr(args, "context", None) == "new":
                tab_result["cleanup"] = after_close(context)
        return emit(
            make(
                False,
                "go",
                "failed to open page",
                data=tab_result,
                failure={
                    "stage": "open",
                    "error_class": tab_result.get("error", "tab_open_failed"),
                    "recovery": {"command": f"br tabs --port {port}"},
                },
            )
        )

    target_id = tab_result["tab"]["id"]
    ready = wait_ready(port, target_id, timeout=8.0, expected_url=url)
    label = getattr(args, "label", None)
    scope = "context" if context is not None else "instance" if label and label != "managed" else "tab"
    data = {"targetId": target_id, "ready": ready, "scope": scope}
    if context is not None:
        data.update(contextId=context["context_id"], contextTtlSec=int(context["ttl_sec"]))
    if label:
        data["label"] = label
    if tab_result.get("lease"):
        lease = tab_result["lease"]
        data["lease"] = {
            k: lease[k]
            for k in ("leaseId", "sessionId", "targetId", "port", "contextId", "role", "policy", "protected", "ttlSec")
            if k in lease
        }
    if tab_result.get("source"):
        data["tabSource"] = tab_result["source"]

    limit = getattr(args, "limit", 80)

    def finish(snap, summary, stage="", error=""):
        refs = snap.get("refs", [])
        write_refs(snapshot_state(target_id, snap, limit), port=port)
        if snap.get("truncated"):
            data["truncated"] = True
        data.update({k: snap[k] for k in ("url", "title", "counts") if k in snap})
        # Keep full dispatch metadata in SQLite. A pinned look returns geometry.
        data["refs"] = [
            {
                k: v
                for k, v in ref.items()
                if k != "rect"
                and not (
                    (k == "occluded" and v is False) or (k == "currentValue" and ref.get("tag") == "button" and v == "")
                )
            }
            for ref in refs
        ]
        failure = {"stage": stage, "error_class": error, "symptoms": [summary]} if stage else None
        return emit(make(not stage, "go", summary, data=data, failure=failure))

    if not ready.get("ok"):
        return finish({}, "page load timeout", "ready", "ready_timeout")
    navigation = _navigation_check(port, target_id, expected_url=url, allowed_hosts=allowed_hosts)
    data["navigation"] = navigation
    if not navigation.get("ok"):
        error = navigation.get("error") or "navigation failed"
        reason = "chrome error page" if error == "chrome_error_page" else error
        return finish({}, f"page load failed: {reason}", "navigation", "navigation_failed")

    action = getattr(args, "do", None)
    condition = getattr(args, "wait_for", None)
    if action:
        before = _snapshot_refs(port, target_id, limit)
        if not before:
            return finish({}, "page snapshot failed before action", "snapshot", "snapshot_failed")
        mismatch = _binding_error(port, tab_result)
        if mismatch:
            return emit(make(False, "go", mismatch, data=data, failure={"stage": "binding", "error_class": mismatch}))
        data["do"] = _execute_do_dispatch(port, target_id, action, before)
        if not data["do"].get("ok"):
            return finish(
                _snapshot_refs(port, target_id, limit), "page loaded but action failed", "do", "action_failed"
            )
    if condition:
        satisfied = _execute_wait(port, target_id, condition, timeout=10.0)
        data["wait"] = {"condition": condition, "satisfied": satisfied}
        if not satisfied:
            summary = "action completed but wait timed out" if action else "page loaded but wait timed out"
            return finish(_snapshot_refs(port, target_id, limit), summary, "wait", "wait_timeout")
    snap = _snapshot_refs(port, target_id, limit)
    if not snap:
        return finish({}, "page snapshot failed", "snapshot", "snapshot_failed")
    return finish(snap, "page loaded")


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
