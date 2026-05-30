"""Agent facade: go/look/do/fetch/wait — high-level, auto-recovering, minimal output."""

from __future__ import annotations

import argparse
import json
import time
from typing import Any

from agent_browser import cdp
from agent_browser.agent_output import (
    emit_agent,
    emit_agent_error,
    format_action_result,
    format_changes,
    format_fetch_result,
    format_refs,
    format_wait_result,
    is_agent_mode,
)
from agent_browser.auto_recover import ensure_tab
from agent_browser.commands.page import dom_signature, page_snapshot, wait_ready
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, make
from agent_browser.state import append_event, read_refs, write_refs


def cmd_go(args: argparse.Namespace) -> int:
    url = getattr(args, "url", "")
    port = getattr(args, "port", BRIDGE_PORT)

    tab_result = ensure_tab(port, url=url)
    if not tab_result["ok"]:
        if is_agent_mode(args):
            return emit_agent_error(tab_result.get("error", "failed to open page"))
        return emit(make(False, "go", "failed to open page", data=tab_result), compact=True)

    tab = tab_result["tab"]
    wait_ready(port, tab["id"], timeout=8.0, expected_url=url)

    filter_opts = {"interactive_only": True, "compact": True, "max_depth": 0, "selector": "", "include_urls": True}
    snapshot = page_snapshot(port, tab["id"], mode="refs", limit=80, filter_opts=filter_opts)

    if not snapshot.get("ok"):
        if is_agent_mode(args):
            return emit_agent_error("snapshot failed after page load")
        return emit(make(False, "go", "snapshot failed", data=snapshot), compact=True)

    snap = snapshot.get("snapshot", {})
    refs = snap.get("refs", [])
    write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()})

    # Golden path: --do and --wait
    do_action = getattr(args, "do", None)
    wait_cond = getattr(args, "wait_for", None)

    if do_action:
        do_result = _execute_do(port, tab["id"], do_action, refs)
        if not do_result.get("ok") and is_agent_mode(args):
            return emit_agent_error(do_result.get("error", "action failed"))
        if wait_cond:
            _execute_wait(port, tab["id"], wait_cond, timeout=10.0)
        snapshot = page_snapshot(port, tab["id"], mode="refs", limit=80, filter_opts=filter_opts)
        snap = snapshot.get("snapshot", {}) if snapshot.get("ok") else snap
        refs = snap.get("refs", [])
        write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()})
    elif wait_cond:
        _execute_wait(port, tab["id"], wait_cond, timeout=10.0)
        snapshot = page_snapshot(port, tab["id"], mode="refs", limit=80, filter_opts=filter_opts)
        snap = snapshot.get("snapshot", {}) if snapshot.get("ok") else snap
        refs = snap.get("refs", [])

    if is_agent_mode(args):
        return emit_agent(format_refs(refs, url=snap.get("url", url), title=snap.get("title", "")))

    return emit(
        make(
            True,
            "go",
            "page loaded",
            data={"url": snap.get("url"), "title": snap.get("title"), "refs": refs, "counts": snap.get("counts")},
        ),
        compact=True,
    )


def cmd_look(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    selector = getattr(args, "selector", "") or ""
    simplified = getattr(args, "simplified", False)
    a11y = getattr(args, "a11y", False)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_agent_mode(args):
            return emit_agent_error("no page open. Use: ab go <url>")
        return emit(make(False, "look", "no tab available", data=tab_result), compact=True)

    tab = tab_result["tab"]

    if a11y:
        from agent_browser.ax_tree import get_ax_snapshot
        from agent_browser.config import CHROME_PORT

        result = get_ax_snapshot(
            tab["id"],
            chrome_port=CHROME_PORT,
            interactive_only=not getattr(args, "all", False),
            max_depth=int(getattr(args, "depth", 0) or 0),
        )
        if not result.get("ok"):
            if is_agent_mode(args):
                return emit_agent_error(result.get("error", "AX tree failed"))
            return emit(make(False, "look", "AX tree failed", data=result), compact=True)

        refs = result.get("refs", [])
        write_refs({"targetId": tab["id"], "refs": refs, "generated_at": time.time()})

        if is_agent_mode(args):
            lines = [f"[a11y] {result['ref_count']} refs ({result['interactive_count']} interactive)"]
            for ref in refs[:80]:
                role = ref.get("role", "")
                name = ref.get("name", "")
                r = ref.get("ref", "")
                marker = "*" if ref.get("interactive") else " "
                lines.append(f'{r}{marker} [{role}] "{name}"')
            return emit_agent("\n".join(lines))
        return emit(make(True, "look", "AX tree snapshot", data=result), compact=True)

    if simplified:
        html_result = cdp.eval_tab(port, tab["id"], "document.documentElement.outerHTML", timeout=10)
        raw_html = (
            html_result.get("response", {}).get("result", {}).get("result", {}).get("value", "")
            if html_result.get("ok")
            else ""
        )
        if raw_html:
            from agent_browser.simplify import estimate_token_reduction, simplify_html

            simple = simplify_html(raw_html)
            reduction = estimate_token_reduction(raw_html, simple)
            if is_agent_mode(args):
                url_r = cdp.eval_tab(port, tab["id"], "location.href", timeout=5)
                page_url = (
                    url_r.get("response", {}).get("result", {}).get("result", {}).get("value", "")
                    if url_r.get("ok")
                    else ""
                )
                header = f"[{page_url}] simplified ({reduction:.0%} reduced)"
                return emit_agent(f"{header}\n{simple[:8000]}")
            return emit(
                make(
                    True,
                    "look",
                    "simplified DOM",
                    data={
                        "simplified": simple[:12000],
                        "reduction": f"{reduction:.0%}",
                        "original_chars": len(raw_html),
                        "simplified_chars": len(simple),
                    },
                ),
                compact=True,
            )
        if is_agent_mode(args):
            return emit_agent_error("failed to get page HTML")
        return emit(make(False, "look", "failed to get HTML"), compact=True)

    filter_opts = {
        "interactive_only": not getattr(args, "all", False),
        "compact": True,
        "max_depth": int(getattr(args, "depth", 0) or 0),
        "selector": selector,
        "include_urls": True,
    }
    snapshot = page_snapshot(
        port, tab["id"], mode="refs", limit=int(getattr(args, "limit", 80) or 80), filter_opts=filter_opts
    )

    if not snapshot.get("ok"):
        if is_agent_mode(args):
            return emit_agent_error("snapshot failed")
        return emit(make(False, "look", "snapshot failed", data=snapshot), compact=True)

    snap = snapshot.get("snapshot", {})
    refs = snap.get("refs", [])
    write_refs({"targetId": tab["id"], "url": snap.get("url"), "refs": refs, "generated_at": time.time()})

    if is_agent_mode(args):
        return emit_agent(format_refs(refs, url=snap.get("url", ""), title=snap.get("title", "")))
    return emit(
        make(True, "look", "page observed", data={"url": snap.get("url"), "refs": refs, "counts": snap.get("counts")}),
        compact=True,
    )


def _cmd_do_batch(args: argparse.Namespace, port: int) -> int:
    """Run multiple actions in one call: --batch '[{"ref":"@e1","action":"fill","value":"x"},{"ref":"@e2","action":"click"}]'.
    Steps run sequentially on the sticky tab; refs are re-read before each step so a
    DOM change from an earlier step is reflected. Stops at the first failed step
    unless the step has continueOnError:true."""
    try:
        steps = json.loads(args.batch)
    except (json.JSONDecodeError, TypeError) as exc:
        if is_agent_mode(args):
            return emit_agent_error(f"invalid --batch JSON: {exc}")
        return emit(make(False, "do", "invalid --batch JSON", data={"error": str(exc)}), compact=True)
    if not isinstance(steps, list) or not steps:
        if is_agent_mode(args):
            return emit_agent_error("--batch must be a non-empty JSON array of steps")
        return emit(make(False, "do", "--batch must be a non-empty array"), compact=True)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_agent_mode(args):
            return emit_agent_error("no page open. Use: ab go <url>")
        return emit(make(False, "do", "no tab available", data=tab_result), compact=True)

    results = []
    all_ok = True
    for i, step in enumerate(steps):
        ref = str(step.get("ref") or "")
        action = str(step.get("action") or "click")
        value = step.get("value")
        refs_state = read_refs()
        refs = refs_state.get("refs", []) if isinstance(refs_state.get("refs"), list) else []
        target_id = refs_state.get("targetId") or tab_result["tab"]["id"]
        try:
            idx = int(ref.lstrip("@e")) - 1
        except ValueError:
            results.append({"step": i, "ref": ref, "ok": False, "error": "invalid ref"})
            all_ok = False
            if not step.get("continueOnError"):
                break
            continue
        if idx < 0 or idx >= len(refs):
            results.append({"step": i, "ref": ref, "ok": False, "error": f"ref not found ({len(refs)} available)"})
            all_ok = False
            if not step.get("continueOnError"):
                break
            continue
        r = _execute_do(port, target_id, f"{action} {ref}" + (f" {value}" if value else ""), refs)
        ok = bool(r.get("ok"))
        results.append({"step": i, "ref": ref, "action": action, "ok": ok, "result": r})
        append_event("do", {"ref": ref, "action": action, "ok": ok, "batch": True})
        if not ok:
            all_ok = False
            if not step.get("continueOnError"):
                break

    if is_agent_mode(args):
        lines = [
            f"step {r['step']} {r.get('action', '')} {r['ref']}: {'OK' if r['ok'] else 'FAIL ' + str(r.get('error') or (r.get('result') or {}).get('error', ''))}"
            for r in results
        ]
        lines.append(f"batch: {sum(1 for r in results if r['ok'])}/{len(steps)} ok")
        return emit_agent("\n".join(lines))
    return emit(
        make(
            all_ok,
            "do",
            f"batch {sum(1 for r in results if r['ok'])}/{len(steps)} ok",
            data={"steps": len(steps), "results": results},
        ),
        compact=True,
    )


def cmd_do(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    if getattr(args, "batch", None):
        return _cmd_do_batch(args, port)
    ref = getattr(args, "ref", "") or ""
    action = getattr(args, "action", "") or "click"
    value = getattr(args, "value", None)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_agent_mode(args):
            return emit_agent_error("no page open. Use: ab go <url>")
        return emit(make(False, "do", "no tab available", data=tab_result), compact=True)

    tab = tab_result["tab"]
    refs_state = read_refs()
    refs = refs_state.get("refs", []) if isinstance(refs_state.get("refs"), list) else []
    target_id = refs_state.get("targetId") or tab["id"]

    if not ref:
        if is_agent_mode(args):
            return emit_agent_error("missing ref. Use: ab do @e1 click")
        return emit(make(False, "do", "ref required"), compact=True)

    try:
        idx = int(str(ref).lstrip("@e")) - 1
    except ValueError:
        if is_agent_mode(args):
            return emit_agent_error(f"invalid ref: {ref}. Format: @e1, @e2, ...")
        return emit(make(False, "do", f"invalid ref: {ref}"), compact=True)

    if idx < 0 or idx >= len(refs):
        if is_agent_mode(args):
            return emit_agent_error(f"ref {ref} not found ({len(refs)} available). Run: ab look")
        return emit(make(False, "do", "ref not found", data={"ref": ref, "available": len(refs)}), compact=True)

    before = dom_signature(page_snapshot(port, target_id, mode="all", limit=10).get("snapshot"))

    result = _execute_do(port, target_id, f"{action} {ref}" + (f" {value}" if value else ""), refs)

    after_snap = page_snapshot(port, target_id, mode="all", limit=10).get("snapshot")
    after = dom_signature(after_snap)
    changes = {
        "url_changed": before.get("url") != after.get("url"),
        "element_delta": int(after.get("refs") or 0) - int(before.get("refs") or 0),
        "visible_delta": int(after.get("textLength") or 0) - int(before.get("textLength") or 0),
    }

    append_event("do", {"ref": ref, "action": action, "ok": result.get("ok")})

    if is_agent_mode(args):
        line = format_action_result(result, ref=ref, action=action)
        change_line = format_changes(changes)
        return emit_agent(f"{line}\n{change_line}" if change_line else line)
    return emit(
        make(
            result.get("ok", False),
            "do",
            "action done" if result.get("ok") else "action failed",
            data={"ref": ref, "action": action, "result": result, "changes": changes},
        ),
        compact=True,
    )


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


def cmd_eval(args: argparse.Namespace) -> int:
    """Evaluate arbitrary JavaScript in the current page context and return the value.

    Runs on the page target (so document/fetch/window exist) with awaitPromise so
    async expressions (e.g. `await fetch(...)`) resolve. This is the page-context
    eval that `do get` (element-only) and `browser-cdp-command Runtime.evaluate`
    (browser target, no page context) cannot do.
    """
    port = getattr(args, "port", BRIDGE_PORT)
    expression = getattr(args, "expression", "") or ""
    timeout = float(getattr(args, "timeout", 20.0) or 20.0)
    if not expression.strip():
        if is_agent_mode(args):
            return emit_agent_error("empty expression. Use: ab eval '<js>'")
        return emit(make(False, "eval", "empty expression", data={}), compact=True)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_agent_mode(args):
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

    if is_agent_mode(args):
        if err:
            return emit_agent_error(f"eval error: {err}")
        if value is None and body_mode:
            return emit_agent("(no return value)")
        return emit_agent(json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value)
    ok = err is None
    return emit(
        make(
            ok, "eval", "eval done" if ok else "eval failed", data={"value": value, "error": err, "bodyMode": body_mode}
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
    quote = None  # active string delimiter: ' " `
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


def cmd_wait(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    condition = getattr(args, "condition", "") or "load"
    value = getattr(args, "value", None)
    timeout = float(getattr(args, "timeout", 15.0) or 15.0)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_agent_mode(args):
            return emit_agent_error("no page open")
        return emit(make(False, "wait", "no tab available"), compact=True)

    tab = tab_result["tab"]
    satisfied = _execute_wait(port, tab["id"], f"{condition}:{value}" if value else condition, timeout=timeout)

    if is_agent_mode(args):
        return emit_agent(format_wait_result(satisfied, condition=condition, value=value or ""))
    return emit(
        make(
            satisfied,
            "wait",
            "wait satisfied" if satisfied else "wait timeout",
            data={"condition": condition, "value": value, "satisfied": satisfied},
        ),
        compact=True,
    )


def _execute_do(port: int, target_id: str, do_str: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
    parts = do_str.strip().split()
    if not parts:
        return {"ok": False, "error": "empty action"}

    action = parts[0] if parts[0] not in ("@e",) and not parts[0].startswith("@e") else "click"
    ref_str = ""
    val = None

    for i, p in enumerate(parts):
        if p.startswith("@e"):
            ref_str = p
        elif p in ("click", "fill", "type", "press", "scroll", "get"):
            action = p
        else:
            if action in ("fill", "type") and ref_str:
                val = " ".join(parts[i:])
                break
            elif val is None:
                val = p

    if not ref_str:
        ref_str = parts[1] if len(parts) > 1 and parts[1].startswith("@e") else ""
    if not ref_str:
        return {"ok": False, "error": "no ref in action string"}

    try:
        idx = int(ref_str.lstrip("@e")) - 1
    except ValueError:
        return {"ok": False, "error": f"invalid ref: {ref_str}"}

    if idx < 0 or idx >= len(refs):
        return {"ok": False, "error": f"ref {ref_str} out of range (max @e{len(refs)})"}

    payload = json.dumps({"idx": idx, "action": action, "value": val})
    script = f"""
(async (payload) => {{
  const {{idx, action, value}} = payload;
  const visible = (e) => {{ const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0; }};
  const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick],[tabindex]')).filter(visible).slice(0,160);
  const e = nodes[idx]; if (!e) return {{ok:false, error:'element_gone'}};
  e.scrollIntoView({{block:'center'}});
  if (action === 'click') {{ e.click(); return {{ok:true, action, tag:e.tagName.toLowerCase(), url:location.href}}; }}
  if (action === 'fill' || action === 'type') {{ e.focus(); e.value = value || ''; e.dispatchEvent(new Event('input',{{bubbles:true}})); e.dispatchEvent(new Event('change',{{bubbles:true}})); return {{ok:true, action, tag:e.tagName.toLowerCase()}}; }}
  if (action === 'press') {{ e.focus(); e.dispatchEvent(new KeyboardEvent('keydown',{{key:value||'Enter',bubbles:true}})); e.dispatchEvent(new KeyboardEvent('keyup',{{key:value||'Enter',bubbles:true}})); return {{ok:true, action, key:value||'Enter'}}; }}
  if (action === 'get') return {{ok:true, action, text:(e.innerText||e.value||'').trim().slice(0,500), href:e.href||null, tag:e.tagName.toLowerCase()}};
  if (action === 'scroll') {{ e.scrollIntoView({{block:'center',behavior:'smooth'}}); return {{ok:true, action, tag:e.tagName.toLowerCase()}}; }}
  return {{ok:false, error:'unsupported action: '+action}};
}})({payload})
"""
    result = cdp.eval_tab(port, target_id, script, timeout=10)
    value_out = (
        result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    )
    if isinstance(value_out, dict):
        return value_out
    return {"ok": False, "error": "eval failed"}


def _execute_wait(port: int, target_id: str, condition_str: str, *, timeout: float = 15.0) -> bool:
    if ":" in condition_str:
        cond_type, cond_value = condition_str.split(":", 1)
    else:
        cond_type, cond_value = condition_str, ""

    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond_type == "load":
            r = cdp.eval_tab(port, target_id, "document.readyState", timeout=5)
            val = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
            if val in ("interactive", "complete"):
                return True
        elif cond_type == "selector":
            r = cdp.eval_tab(port, target_id, f"Boolean(document.querySelector({json.dumps(cond_value)}))", timeout=5)
            val = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
            if val:
                return True
        elif cond_type == "text":
            r = cdp.eval_tab(
                port,
                target_id,
                f"(document.body&&document.body.innerText||'').includes({json.dumps(cond_value)})",
                timeout=5,
            )
            val = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
            if val:
                return True
        elif cond_type in ("idle", "network-idle"):
            # Real network-idle: poll the page's in-flight fetch/XHR counter
            # (installed lazily) plus resource-timing recency. Idle = no tracked
            # in-flight requests and no new resource entries for a quiet window.
            quiet_needed = float(cond_value) if cond_value else 0.6
            if _network_idle(port, target_id, quiet_needed=quiet_needed, deadline=deadline):
                return True
        time.sleep(0.4)
    return False


_IDLE_PROBE_JS = """
(function(){
  if(!window.__abNet){
    window.__abNet={inflight:0,last:performance.now()};
    var of=window.fetch;
    if(of && !of.__abWrapped){
      window.fetch=function(){window.__abNet.inflight++;window.__abNet.last=performance.now();
        return of.apply(this,arguments).finally(function(){window.__abNet.inflight--;window.__abNet.last=performance.now();});};
      window.fetch.__abWrapped=true;
    }
    var ox=window.XMLHttpRequest && window.XMLHttpRequest.prototype.send;
    if(ox && !ox.__abWrapped){
      window.XMLHttpRequest.prototype.send=function(){window.__abNet.inflight++;window.__abNet.last=performance.now();
        this.addEventListener('loadend',function(){window.__abNet.inflight--;window.__abNet.last=performance.now();});
        return ox.apply(this,arguments);};
      window.XMLHttpRequest.prototype.send.__abWrapped=true;
    }
  }
  var res=performance.getEntriesByType('resource');
  var lastRes=res.length?res[res.length-1].responseEnd:0;
  var quietMs=performance.now()-Math.max(window.__abNet.last,lastRes);
  return JSON.stringify({inflight:window.__abNet.inflight,quietMs:quietMs,readyState:document.readyState});
})()
"""


def _network_idle(port: int, target_id: str, *, quiet_needed: float, deadline: float) -> bool:
    quiet_ms_needed = quiet_needed * 1000.0
    while time.time() < deadline:
        r = cdp.eval_tab(port, target_id, _IDLE_PROBE_JS.strip(), timeout=5)
        raw = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
        if isinstance(raw, str):
            try:
                st = json.loads(raw)
            except Exception:
                st = {}
            if (
                st.get("readyState") == "complete"
                and int(st.get("inflight") or 0) == 0
                and float(st.get("quietMs") or 0) >= quiet_ms_needed
            ):
                return True
        time.sleep(0.3)
    return False


def cmd_hook(args: argparse.Namespace) -> int:
    """Route hook/intercept requests to jsh automatically."""
    import subprocess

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
    """Route network capture to jsh or ab network."""
    import subprocess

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
        from agent_browser.commands.interaction import cmd_observe

        args.command = "observe"
        args.mode = "all"
        return cmd_observe(args)
    except subprocess.TimeoutExpired:
        if is_agent_mode(args):
            return emit_agent_error("capture timed out")
        return emit(make(False, "capture", "timeout"), compact=True)
