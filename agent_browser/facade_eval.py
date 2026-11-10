"""Facade `eval` command: evaluate JavaScript in the page context and return its value."""

from __future__ import annotations

import argparse
import json
from typing import Any

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, is_human_mode
from agent_browser.auto_recover import ensure_tab
from agent_browser.envelope import emit, make


def cmd_eval(args: argparse.Namespace) -> int:
    """Evaluate arbitrary JavaScript in the current page context and return the value.

    Runs on the page target (so document/fetch/window exist) with awaitPromise so
    async expressions (e.g. `await fetch(...)`) resolve. This is the page-context
    eval that `do get` (element-only) and `browser-cdp-command Runtime.evaluate`
    (browser target, no page context) cannot do.
    """
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("eval", route, args)
    port, label = route["port"], route.get("live_label")
    expression = getattr(args, "expression", "") or ""
    timeout = float(getattr(args, "timeout", 20.0) or 20.0)

    if not expression.strip():
        if is_human_mode(args):
            return emit_agent_error("empty expression. Use: ab eval '<js>'")
        return emit(make(False, "eval", "empty expression", data={}), compact=True)

    if label:
        from agent_browser.label_route import label_eval
        prefer_tab = getattr(args, "tab", None)
        result = label_eval(label, expression, timeout=timeout, prefer_tab=prefer_tab, follow_active=bool(getattr(args, "active", False)))
        if is_human_mode(args):
            if not result.get("ok"):
                return emit_agent_error(result.get("error", "label eval failed"))
            value = result.get("result")
            out = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
            return emit_agent(out)
        value = result.get("result") if result.get("ok") else None
        data = {**result, "result": value, "value": value}
        return emit(make(result.get("ok", False), "eval", "eval done" if result.get("ok") else "eval failed", data=data), compact=True)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_human_mode(args):
            return emit_agent_error("no page open. Use: ab go <url>")
        return emit(make(False, "eval", "no tab available", data=tab_result), compact=True)

    tab = tab_result["tab"]

    # Pick the wrapper shape ONCE by static inspection (no trial execution, so a
    # side-effecting expression is never run twice). Statement bodies declare/return/
    # throw or chain top-level statements; everything else is an expression that we
    # auto-return. CDP's native exceptionDetails reports errors — no .catch sentinel
    # (which could collide with a user value) and no SyntaxError string-matching.
    if _looks_like_statements(expression):
        wrapped = f"(async () => {{ {expression}\n }})()"
        body_mode = True
    else:
        wrapped = f"(async () => {{ return ({expression}\n); }})()"
        body_mode = False

    # --monitor (opt in): snapshot a DOM baseline before the eval so we can report
    # what the script changed (covers the old exec command's use case).
    monitor_on = bool(getattr(args, "monitor", False))
    if monitor_on:
        from agent_browser.monitor import start_monitor

        monitor_on = start_monitor(port, tab["id"])

    res = cdp.eval_tab(port, tab["id"], wrapped, timeout=timeout)
    if not res.get("ok"):
        # CDP-level error can live in response.error (daemon/node) or in res.error.
        resp_err = (res.get("response") or {}).get("error") if isinstance(res.get("response"), dict) else None
        if isinstance(resp_err, dict) and resp_err.get("message"):
            err = _clarify_eval_error(str(resp_err["message"]))
        else:
            err = _clarify_eval_error(res.get("error") or "cdp eval failed")
        value = None
    else:
        rr = res.get("response", {}).get("result", {})
        exc = rr.get("exceptionDetails")
        err = _exc_text(exc) if exc else None
        value = rr.get("result", {}).get("value") if not err else None

    monitor_changes = None
    if monitor_on:
        from agent_browser.monitor import diff_monitor

        report = diff_monitor(port, tab["id"])
        if report.get("ok"):
            monitor_changes = report

    if is_human_mode(args):
        if err:
            return emit_agent_error(f"eval error: {err}")
        out = "(no return value)" if (value is None and body_mode) else (
            json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        )
        if monitor_changes is not None:
            from agent_browser.monitor import format_changes_report

            mline = format_changes_report(monitor_changes)
            if mline:
                out += f"\n{mline}"
        return emit_agent(out)
    ok = err is None
    return emit(
        make(
            ok,
            "eval",
            "eval done" if ok else "eval failed",
            data={"value": value, "result": value, "error": err, "bodyMode": body_mode, "monitorChanges": monitor_changes},
        ),
        compact=True,
    )


_STMT_START = (
    "const ",
    "let ",
    "var ",
    "if ",
    "if(",
    "for ",
    "for(",
    "while ",
    "while(",
    "function ",
    "function(",
    "return ",
    "return;",
    "throw ",
    "switch ",
    "switch(",
    "do ",
    "do{",
    "try ",
    "try{",
    "class ",
)


def _looks_like_statements(expr: str) -> bool:
    """Heuristic: does this JS need a function-body wrapper (its own return) rather
    than expression auto-return?

    Body mode only when the code STARTS with a statement keyword (const/let/return/
    throw/if/for/...) or has a top-level statement separator (a `;` outside any
    string/bracket with more code after it). A bare expression that merely CONTAINS
    the words return/throw inside a string or call (e.g. `'please return'`,
    `x.includes("return")`, `qs(".throwaway")`) is an expression, not a body — those
    must NOT be misclassified (doing so silently dropped their value)."""
    s = expr.strip()
    if s.startswith(_STMT_START):
        return True
    return _has_top_level_semicolon(s)


def _has_top_level_semicolon(s: str) -> bool:
    """True if there's a `;` at paren/bracket/brace depth 0, outside strings/regex,
    with non-whitespace after it (i.e. multiple top-level statements)."""
    depth = 0
    i = 0
    n = len(s)
    quote = None # active string delimiter: ' " `
    while i < n:
        c = s[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "'\"`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == ";" and depth == 0:
            if s[i + 1 :].strip():
                return True
        i += 1
    return False


def _exc_text(exc: dict[str, Any]) -> str:
    detail = exc.get("exception") or {}
    return str(detail.get("description") or detail.get("className") or exc.get("text") or exc)[:500]


def _clarify_eval_error(err: str) -> str:
    """Surface the real CDP error instead of a generic 'cdp eval failed'. The node
    path packs the CDP error as a JSON string; pull out its message and add a hint
    for the common non-serializable-return case (Symbol/window/etc.)."""
    msg = err
    try:
        inner = json.loads(err) if isinstance(err, str) and err.strip().startswith("{") else None
        if isinstance(inner, dict):
            msg = str(
                inner.get("error", {}).get("message")
                if isinstance(inner.get("error"), dict)
                else inner.get("error") or err
            )
    except Exception:
        msg = err
    if "couldn't be returned by value" in msg or "could not be returned" in msg.lower():
        return (
            f"{msg} (value is not JSON-serializable; return a serializable projection, e.g. String(x) or {{...fields}})"
        )
    return msg
