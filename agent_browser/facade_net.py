"""Facade network commands: page-context `fetch`, plus `hook`/`capture` that route to jsh."""

from __future__ import annotations

import argparse
import json
import subprocess

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, format_fetch_result, is_agent_mode
from agent_browser.auto_recover import ensure_tab
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, make


def cmd_fetch(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    fetch_url = getattr(args, "url", "") or ""
    max_chars = int(getattr(args, "max_chars", 20000) or 20000)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        scratch = ensure_tab(port, url="about:blank", reuse=False)
        if not scratch.get("ok"):
            if is_agent_mode(args):
                return emit_agent_error("no page open for fetch context. Use: ab go <url>")
            return emit(make(False, "fetch", "no tab available", data=tab_result), compact=True)
        tab_result = scratch

    tab = tab_result["tab"]
    expr = f"fetch({json.dumps(fetch_url)}, {{credentials:'include'}}).then(async r => ({{ok:r.ok,status:r.status,url:r.url,headers:Object.fromEntries(r.headers.entries()),text:(await r.text()).slice(0,{max_chars})}}))"
    result = cdp.eval_tab(port, tab["id"], expr, timeout=20)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None

    if is_agent_mode(args):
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
    counts = data.get("counts") or {}
    err = str(data.get("error") or "")
    zero = all(int(counts.get(k) or 0) == 0 for k in ("network", "cdpEvents", "replayCandidates", "storageCookies"))
    return zero and ("no_network_delta" in err or "no_delta" in err)


def cmd_hook(args: argparse.Namespace) -> int:
    """Route hook/intercept requests to jsh automatically."""
    pattern = getattr(args, "pattern", "") or "*"
    port = getattr(args, "port", BRIDGE_PORT)

    # Get current page URL for jsh intercept
    tab_result = ensure_tab(port)
    url = ""
    if tab_result.get("ok"):
        tab = tab_result["tab"]
        r = cdp.eval_tab(port, tab["id"], "location.href", timeout=5)
        url = r.get("response", {}).get("result", {}).get("result", {}).get("value", "") if r.get("ok") else ""

    if not url:
        if is_agent_mode(args):
            return emit_agent_error("no page open. Use: ab go <url> first")
        return emit(make(False, "hook", "no page url available"), compact=True)

    jsh_args = ["jsh", "cdp", "capture-current", "--filter", pattern, "--compact"]
    try:
        result = subprocess.run(jsh_args, capture_output=True, text=True, timeout=20)
        if is_agent_mode(args):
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
                    target_url = data.get("target", {}).get("url", "")
                    return emit_agent(
                        f"No requests matching '{pattern}'{(' on ' + target_url) if target_url else ''}. Try interacting with the page first."
                    )
                return emit_agent_error(f"jsh capture failed: {data.get('error') or data.get('summary') or 'backend error'}")
            count = data.get("count", 0) or data.get("counts", {}).get("network", 0)
            target_url = data.get("target", {}).get("url", "")
            if count > 0:
                return emit_agent(
                    f"Captured {count} requests matching '{pattern}' on {target_url}\nArtifact: {data.get('artifact', '')}"
                )
            return emit_agent(
                f"No requests matching '{pattern}' on {target_url}. Try interacting with the page first."
            )
        print(result.stdout)
        return result.returncode
    except FileNotFoundError:
        if is_agent_mode(args):
            return emit_agent_error("jsh not found. Install jsh for hook/intercept capabilities.")
        return emit(make(False, "hook", "jsh not available"), compact=True)
    except subprocess.TimeoutExpired:
        if is_agent_mode(args):
            return emit_agent_error("jsh hook timed out")
        return emit(make(False, "hook", "timeout"), compact=True)


def cmd_capture(args: argparse.Namespace) -> int:
    """Route network capture to jsh cdp capture-current."""
    filter_str = getattr(args, "filter", "") or ""
    jsh_args = ["jsh", "cdp", "capture-current", "--filter", filter_str, "--compact"]
    try:
        result = subprocess.run(jsh_args, capture_output=True, text=True, timeout=20)
        if is_agent_mode(args):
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
                    target_url = data.get("target", {}).get("url", "")
                    return emit_agent(
                        f"No network captured{(' on ' + target_url) if target_url else ''}. Try interacting with the page first."
                    )
                return emit_agent_error(f"jsh capture failed: {data.get('error') or data.get('summary') or 'backend error'}")
            counts = data.get("counts", {})
            target_url = data.get("target", {}).get("url", "")
            net = counts.get("network", 0)
            replay = counts.get("replayCandidates", 0)
            lines = [f"Captured on {target_url}: {net} network requests, {replay} replay candidates"]
            if data.get("artifact"):
                lines.append(f"Artifact: {data['artifact']}")
            if data.get("next_command"):
                lines.append(f"Next: {data['next_command']}")
            return emit_agent("\n".join(lines))
        print(result.stdout)
        return result.returncode
    except FileNotFoundError:
        if is_agent_mode(args):
            return emit_agent_error("jsh not found. Install jsh for network capture capabilities.")
        return emit(make(False, "capture", "jsh not available"), compact=True)
    except subprocess.TimeoutExpired:
        if is_agent_mode(args):
            return emit_agent_error("capture timed out")
        return emit(make(False, "capture", "timeout"), compact=True)
