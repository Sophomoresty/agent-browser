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
        if is_agent_mode(args):
            return emit_agent_error("no page open for fetch context. Use: ab go <url>")
        return emit(make(False, "fetch", "no tab available", data=tab_result), compact=True)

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
                count = data.get("count", 0) or data.get("counts", {}).get("network", 0)
                target_url = data.get("target", {}).get("url", "")
                if count > 0:
                    return emit_agent(
                        f"Captured {count} requests matching '{pattern}' on {target_url}\nArtifact: {data.get('artifact', '')}"
                    )
                else:
                    return emit_agent(
                        f"No requests matching '{pattern}' on {target_url}. Try interacting with the page first."
                    )
            except json.JSONDecodeError:
                return emit_agent(output[:3000] if output else "hook activated")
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
            except json.JSONDecodeError:
                return emit_agent(output[:3000] if output else "no captures")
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
