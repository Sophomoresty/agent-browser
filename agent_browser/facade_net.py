"""Facade network commands: page-context `fetch`, plus `hook`/`capture` that route to jsh."""

from __future__ import annotations

import argparse
import json
import subprocess

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, format_fetch_result, is_human_mode
from agent_browser.auto_recover import ensure_tab
from agent_browser.config import SESSION_ID
from agent_browser.envelope import emit, make
from agent_browser.facade_common import emit_route_failure, reject_live_label, resolve_command_port
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.target_lifecycle import target_ownership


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


def _jsh_is_empty_capture(data: dict) -> bool:
    """jsh models 'no traffic captured' as ok:false/no_network_delta with all
    counts zero. That's a benign empty result, not a backend failure — callers
    surface it as an actionable hint rather than an error, without faking success.
    Requires an explicit empty marker so a malformed failure envelope (real error,
    no error field) is NOT mistaken for an empty capture."""
    data = _jsh_data(data)
    counts = data.get("counts") or {}
    err = str(data.get("error") or "")
    zero = all(int(counts.get(k) or 0) == 0 for k in ("network", "cdpEvents", "replayCandidates", "storageCookies"))
    return zero and ("no_network_delta" in err or "no_delta" in err)


def _jsh_data(payload: dict) -> dict:
    data = payload.get("data")
    return data if isinstance(data, dict) and str(payload.get("schema") or "").startswith("jsh.envelope.") else payload


def _jsh_error(payload: dict) -> str:
    data = _jsh_data(payload)
    failure = payload.get("failure") if isinstance(payload.get("failure"), dict) else {}
    return str(data.get("error") or failure.get("error_class") or payload.get("error") or payload.get("summary") or "backend error")


def _jsh_capture_args(tab: dict, port: int, filter_value: str) -> list[str] | None:
    target_id = str(tab.get("id") or "")
    ownership = target_ownership(target_id, session_owner_str(), port)
    if not ownership.get("ok"):
        return None
    lease = ownership.get("lease") if isinstance(ownership.get("lease"), dict) else {}
    lease_id = str(lease.get("leaseId") or "")
    if not lease_id:
        return None
    return [
        "jsh",
        "--session-id",
        SESSION_ID,
        "",
        "cdp",
        "capture-current",
        "--target-id",
        target_id,
        "--lease-id",
        lease_id,
        "--port",
        str(port),
        "--filter",
        filter_value]


def cmd_hook(args: argparse.Namespace) -> int:
    """Route hook/intercept requests to jsh automatically."""
    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("hook", route, args)
    if route.get("live_label"):
        return reject_live_label("hook", args)
    pattern = getattr(args, "pattern", "") or "*"
    port = route["port"]

    # Get current page URL for jsh intercept
    tab_result = ensure_tab(port)
    url = ""
    if tab_result.get("ok"):
        tab = tab_result["tab"]
        r = cdp.eval_tab(port, tab["id"], "location.href", timeout=5)
        url = r.get("response", {}).get("result", {}).get("result", {}).get("value", "") if r.get("ok") else ""

    if not url:
        if is_human_mode(args):
            return emit_agent_error("no page open. Use: ab go <url> first")
        return emit(make(False, "hook", "no page url available"), compact=True)

    jsh_args = _jsh_capture_args(tab, port, pattern)
    if not jsh_args:
        if is_human_mode(args):
            return emit_agent_error("current target has no lease owned by this session")
        return emit(make(False, "hook", "target lease unavailable"), compact=True)
    try:
        result = subprocess.run(jsh_args, capture_output=True, text=True, timeout=20)
        if is_human_mode(args):
            output = result.stdout.strip()
            try:
                data = json.loads(output)
            except json.JSONDecodeError:
                # Non-JSON jsh output: a non-zero exit or empty stdout is a backend
                # failure, NOT an empty capture — report honestly, don't fake success.
                if result.returncode != 0 or not output:
                    return emit_agent_error(
                        f"jsh capture failed (exit {result.returncode}): {(result.stderr or output or 'no output').strip()[:300]}"
                    )
                return emit_agent(output[:3000])
            # Valid JSON: a jsh error envelope must surface as an error, not "no match".
            if result.returncode != 0 or data.get("ok") is False:
                if _jsh_is_empty_capture(data):
                    target_url = _jsh_data(data).get("target", {}).get("url", "")
                    return emit_agent(
                        f"No requests matching '{pattern}'{(' on ' + target_url) if target_url else ''}. Try interacting with the page first."
                    )
                return emit_agent_error(f"jsh capture failed: {_jsh_error(data)}")
            inner = _jsh_data(data)
            count = inner.get("count", 0) or inner.get("counts", {}).get("network", 0)
            target_url = inner.get("target", {}).get("url", "")
            if count > 0:
                return emit_agent(
                    f"Captured {count} requests matching '{pattern}' on {target_url}\nArtifact: {inner.get('artifact', '')}"
                )
            return emit_agent(
                f"No requests matching '{pattern}' on {target_url}. Try interacting with the page first."
            )
        print(result.stdout)
        return result.returncode
    except FileNotFoundError:
        if is_human_mode(args):
            return emit_agent_error("jsh not found. Install jsh for hook/intercept capabilities.")
        return emit(make(False, "hook", "jsh not available"), compact=True)
    except subprocess.TimeoutExpired:
        if is_human_mode(args):
            return emit_agent_error("jsh hook timed out")
        return emit(make(False, "hook", "timeout"), compact=True)


def cmd_capture(args: argparse.Namespace) -> int:
    """Route network capture to jsh cdp capture-current."""
    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("capture", route, args)
    if route.get("live_label"):
        return reject_live_label("capture", args)
    filter_str = getattr(args, "filter", "") or ""
    port = route["port"]
    tab_result = ensure_tab(port)
    if not tab_result.get("ok"):
        if is_human_mode(args):
            return emit_agent_error("no tab leased to this session. Use: ab go <url>")
        return emit(make(False, "capture", "target lease unavailable", data=tab_result), compact=True)
    jsh_args = _jsh_capture_args(tab_result["tab"], port, filter_str)
    if not jsh_args:
        if is_human_mode(args):
            return emit_agent_error("current target has no lease owned by this session")
        return emit(make(False, "capture", "target lease unavailable"), compact=True)
    try:
        result = subprocess.run(jsh_args, capture_output=True, text=True, timeout=20)
        if is_human_mode(args):
            output = result.stdout.strip()
            try:
                data = json.loads(output)
            except json.JSONDecodeError:
                if result.returncode != 0 or not output:
                    return emit_agent_error(
                        f"jsh capture failed (exit {result.returncode}): {(result.stderr or output or 'no output').strip()[:300]}"
                    )
                return emit_agent(output[:3000])
            if result.returncode != 0 or data.get("ok") is False:
                if _jsh_is_empty_capture(data):
                    target_url = _jsh_data(data).get("target", {}).get("url", "")
                    return emit_agent(
                        f"No network captured{(' on ' + target_url) if target_url else ''}. Try interacting with the page first."
                    )
                return emit_agent_error(f"jsh capture failed: {_jsh_error(data)}")
            inner = _jsh_data(data)
            counts = inner.get("counts", {})
            target_url = inner.get("target", {}).get("url", "")
            net = counts.get("network", 0)
            replay = counts.get("replayCandidates", 0)
            lines = [f"Captured on {target_url}: {net} network requests, {replay} replay candidates"]
            if inner.get("artifact"):
                lines.append(f"Artifact: {inner['artifact']}")
            if inner.get("next_command"):
                lines.append(f"Next: {inner['next_command']}")
            return emit_agent("\n".join(lines))
        print(result.stdout)
        return result.returncode
    except FileNotFoundError:
        if is_human_mode(args):
            return emit_agent_error("jsh not found. Install jsh for network capture capabilities.")
        return emit(make(False, "capture", "jsh not available"), compact=True)
    except subprocess.TimeoutExpired:
        if is_human_mode(args):
            return emit_agent_error("capture timed out")
        return emit(make(False, "capture", "timeout"), compact=True)
