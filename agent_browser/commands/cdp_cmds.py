"""browser-cdp-command: raw CDP escape hatch for what go/look/do/eval/fetch cannot reach."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from agent_browser import cdp
from agent_browser.auto_recover import ensure_tab
from agent_browser.config import BRIDGE_PORT, CHROME_PORT
from agent_browser.envelope import emit, fail, make
from agent_browser.facade_common import emit_route_failure, reject_live_label, resolve_command_port

COMMAND = "browser-cdp-command"
# Domains served by the browser endpoint; every other domain runs on this session's primary tab.
BROWSER_DOMAINS = frozenset({"Browser", "Storage", "Target", "Network", "SystemInfo", "Extensions"})


def _load_params(raw: str) -> dict[str, Any] | None:
    text = raw or "{}"
    try:
        params = json.loads(text)
    except json.JSONDecodeError:
        try:
            candidate = Path(text)
            if not candidate.is_file():
                return None
            params = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
    return params if isinstance(params, dict) else None


def _inner_error(result: dict[str, Any]) -> str | None:
    # A transport ok is not success: CDP reports failures in response.error / exceptionDetails.
    if not result.get("ok"):
        return str(result.get("error") or "cdp call failed")
    response = result.get("response")
    if not isinstance(response, dict):
        return "cdp call returned no response"
    error = response.get("error")
    if error:
        return str(error.get("message") or error) if isinstance(error, dict) else str(error)
    details = (response.get("result") or {}).get("exceptionDetails")
    if details:
        return str((details.get("exception") or {}).get("description") or details.get("text") or "exception")
    return None


def cmd_browser_cdp_command(args: argparse.Namespace) -> int:
    method = str(args.method)
    params = _load_params(args.params_json)
    if params is None:
        return fail(
            COMMAND,
            "params_json_invalid",
            error_class="invalid_args",
            recovery="br browser-cdp-command <method> --params-json <json-object-or-file>",
        )
    if (
        method
        in {
            "Browser.close",
            "Browser.setDownloadBehavior",
            "Page.setDownloadBehavior",
            "Page.close",
            "Page.bringToFront",
        }
        or method.startswith("Target.")
        or "browserContextId" in params
    ):
        return fail(
            COMMAND,
            "managed lifecycle requires exact leases",
            error_class="managed_lifecycle_required",
            recovery="br tabs",
        )
    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure(COMMAND, route, args)
    if route.get("live_label"):
        return reject_live_label(COMMAND, args)
    port = int(route["port"])
    timeout = float(args.timeout)
    if method.split(".", 1)[0] in BROWSER_DOMAINS:
        if getattr(args, "tab", None):
            return fail(COMMAND, "browser-scoped method cannot target a tab", error_class="invalid_args")
        scope = "browser"
        # Keep browser-scoped diagnostics on the direct managed endpoint.
        if port == BRIDGE_PORT:
            port = CHROME_PORT
        info = cdp.version(port)
        ws_url = info.get("webSocketDebuggerUrl") if info else None
        if not ws_url:
            return fail(
                COMMAND,
                "bridge_not_ready",
                error_class="bridge_not_ready",
                recovery="br bridge-up",
            )
        result = cdp.node_cdp_call(ws_url, method, params, timeout=timeout)
    else:
        scope = "page"
        pinned = getattr(args, "tab", None)
        tab_result = ensure_tab(port, target_id=pinned) if pinned else ensure_tab(port)
        if not tab_result.get("ok"):
            return emit(make(False, COMMAND, "no tab available", data=tab_result))
        result = cdp.tab_cdp_call(port, tab_result["tab"]["id"], method, params, timeout=timeout)
    error = _inner_error(result)
    failure = (
        None
        if error is None
        else {"error_class": "cdp_error", "symptoms": [error], "recovery": {"command": "br bridge-health"}}
    )
    summary = method if error is None else method + " failed"
    data = {**result, "scope": scope, "cdpPort": port}
    return emit(make(error is None, COMMAND, summary, data=data, failure=failure))
