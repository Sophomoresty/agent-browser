# Derived from GenericAgent (MIT License)
# Copyright (c) 2025 lsdefine
# Adapted for agent-browser-cli CDP integration
#
# Python side of simphtml page perception: inject simphtml_inject.js, run its
# window.__ab_simphtml entry on the page target, then post-process the returned
# HTML (attribute whitelist, URL truncation, token-budget truncation) using the
# stdlib html.parser — no BeautifulSoup dependency.

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from agent_browser import cdp

_INJECT_PATH = Path(__file__).with_name("simphtml_inject.js")
_INJECT_JS: str | None = None

# simphtml evals can be heavy on big DOMs; use a direct node CDP call with a generous
# budget instead of the pooled path's default timeout.
SIMPHTML_TIMEOUT = 30.0

# Attribute whitelist (GA optimize_html_for_tokens). Anything else is dropped,
# except data-* > 20 chars which collapses to __data__ and data-v* which is removed.
_KEEP_ATTRS = frozenset(
    [
        "id", "class", "name", "src", "href", "alt", "value", "type", "placeholder",
        "disabled", "checked", "selected", "readonly", "required", "multiple",
        "role", "aria-label", "aria-expanded", "aria-hidden", "contenteditable",
        "title", "for", "action", "method", "target", "colspan", "rowspan",
        "data-tag", "data-selected", "data-iframe-content"]
)

_VOID_TAGS = frozenset(
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]
)
_DROP_TAGS = frozenset(["script", "style", "noscript", "template"])


def _load_inject_js() -> str:
    global _INJECT_JS
    if _INJECT_JS is None:
        _INJECT_JS = _INJECT_PATH.read_text(encoding="utf-8")
    return _INJECT_JS


def _eval_simphtml(port: int, target_id: str, opts: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    """Run window.__ab_simphtml(opts) on the page via a DIRECT node CDP call.

    Always re-sends the self-contained inject script first (idempotent guard in
    the JS makes re-injection cheap and keeps it navigation-safe). Bypasses the
    pooled websocket path so the 30s budget is honored end to end."""
    inject = _load_inject_js()
    expr = f"{inject}\n;(window.__ab_simphtml && window.__ab_simphtml({json.dumps(opts)})) || JSON.stringify({{ok:false,error:'inject_failed',refs:[]}})"
    tab = next((t for t in cdp.tabs(port) if t.get("id") == target_id), None)
    if not tab or not tab.get("webSocketDebuggerUrl"):
        return {"ok": False, "error": "tab_not_found", "targetId": target_id}
    res = cdp.node_cdp_call(
        tab["webSocketDebuggerUrl"],
        "Runtime.evaluate",
        {"expression": expr, "awaitPromise": True, "returnByValue": True},
        timeout=timeout,
    )
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "cdp eval failed", "raw": res}
    rr = res.get("response", {}).get("result", {})
    exc = rr.get("exceptionDetails")
    if exc:
        detail = exc.get("exception") or {}
        return {"ok": False, "error": str(detail.get("description") or exc.get("text") or exc)[:500]}
    raw_value = rr.get("result", {}).get("value")
    if not isinstance(raw_value, str):
        return {"ok": False, "error": "simphtml returned non-string", "raw": raw_value}
    try:
        parsed = json.loads(raw_value)
    except json.JSONDecodeError as exc2:
        return {"ok": False, "error": f"simphtml non-json: {exc2}"}
    if not parsed.get("ok"):
        return {"ok": False, "error": parsed.get("error", "simphtml_error"), "snapshot": parsed}
    return {"ok": True, "snapshot": parsed}


def _clean_attrs(tag: str, attrs: list[tuple[str, str | None]]) -> list[tuple[str, str]]:
    """Apply GA's attribute whitelist + URL/value truncation to one element."""
    out: list[tuple[str, str]] = []
    for name, raw in attrs:
        val = raw if raw is not None else ""
        if name == "src":
            if val.startswith("data:"):
                val = "__img__"
            elif len(val) > 30:
                val = "__url__"
        elif name == "href" and len(val) > 30:
            val = "__link__"
        elif name == "action" and len(val) > 30:
            val = "__url__"
        elif name in ("value", "title", "alt") and len(val) > 100:
            val = val[:50] + " ..."
        if name in _KEEP_ATTRS:
            out.append((name, val))
        elif name.startswith("data-v"):
            continue
        elif name.startswith("data-"):
            out.append((name, "__data__" if len(val) > 20 else val))
        # everything else dropped
    return out


class _Optimizer(HTMLParser):
    """Rewrites HTML applying the attribute whitelist; drops script/style; strips
    style attrs and svg contents. Mirrors GA optimize_html_for_tokens on the
    stdlib parser so no external dependency is added."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0 # inside a dropped tag (script/style/svg)
        self._skip_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth:
            if tag == self._skip_tag:
                self._skip_depth += 1
            return
        if tag in _DROP_TAGS or tag == "svg":
            self._skip_depth = 1
            self._skip_tag = tag
            return
        cleaned = _clean_attrs(tag, attrs)
        attr_str = "".join(f' {n}="{_esc(v)}"' if v != "" else f" {n}" for n, v in cleaned)
        if tag in _VOID_TAGS:
            self.parts.append(f"<{tag}{attr_str}/>")
        else:
            self.parts.append(f"<{tag}{attr_str}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth:
            return
        if tag in _DROP_TAGS or tag == "svg":
            return
        cleaned = _clean_attrs(tag, attrs)
        attr_str = "".join(f' {n}="{_esc(v)}"' if v != "" else f" {n}" for n, v in cleaned)
        self.parts.append(f"<{tag}{attr_str}/>")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth:
            if tag == self._skip_tag:
                self._skip_depth -= 1
                if self._skip_depth == 0:
                    self._skip_tag = None
            return
        if tag in _VOID_TAGS:
            return
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self.parts.append(_esc_text(data))

    def result(self) -> str:
        return "".join(self.parts)


def _esc(v: str) -> str:
    return v.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _esc_text(v: str) -> str:
    return v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def optimize_html_for_tokens(html: str) -> str:
    if not html:
        return ""
    opt = _Optimizer()
    try:
        opt.feed(html)
        opt.close()
    except Exception:
        return html
    return opt.result()


def smart_truncate(html: str, budget: int) -> str:
    """Trim optimized HTML to a character budget. Keeps the head of the document
    (where the main content and earliest refs live) and appends a marker so the
    truncation is honest, never silently dropped. Cuts at the last tag boundary
    before the budget so we never emit a half-written tag like `<div class="fo`."""
    if len(html) <= budget:
        return html
    over = len(html) - budget
    marker = f"<!-- [TRUNCATED {over // 1000}k chars] -->"
    keep = max(budget - len(marker), 0)
    head = html[:keep]
    # Back off to the last completed tag (or text run) so the slice isn't mid-tag.
    last_gt = head.rfind(">")
    last_lt = head.rfind("<")
    if last_lt > last_gt: # an unclosed '<' tail — drop the partial tag
        head = head[:last_lt]
    return head + marker


def simphtml_snapshot(
    port: int,
    target_id: str,
    *,
    limit: int = 200,
    max_html_chars: int = 35000,
    text_only: bool = False,
    timeout: float = SIMPHTML_TIMEOUT,
) -> dict[str, Any]:
    """Capture a simphtml snapshot: simplified DOM + interactive refs.

    Returns {ok, snapshot: {url, title, refs, html, text, counts}} where refs
    carry cssSelector for precise `do` targeting. On failure returns
    {ok: False, error, ...} — never a fake-success empty snapshot."""
    res = _eval_simphtml(port, target_id, {"limit": limit, "text_only": text_only}, timeout=timeout)
    if not res.get("ok"):
        # First injection failure can be CSP blocking the inline script — disable
        # CSP best-effort and retry once before reporting an honest failure.
        from agent_browser.auto_recover import _bypass_csp

        _bypass_csp(port, target_id)
        res = _eval_simphtml(port, target_id, {"limit": limit, "text_only": text_only}, timeout=timeout)
    if not res.get("ok"):
        return res
    snap = res["snapshot"]
    refs = snap.get("refs") or []
    # Keep false, zero and empty input values. Only omit absent attributes.
    refs = [{k: v for k, v in item.items() if v is not None} for item in refs[:limit]]
    html = str(snap.get("html") or "")
    optimized = ""
    if html:
        optimized = optimize_html_for_tokens(html)
        if len(optimized) > max_html_chars:
            optimized = smart_truncate(optimized, max_html_chars)
    out = {
        "url": snap.get("url"),
        "title": snap.get("title"),
        "readyState": snap.get("readyState"),
        "refs": refs,
        "html": optimized,
        "text": str(snap.get("text") or ""),
        "counts": {
            "refs": len(refs),
            "htmlLength": len(optimized),
            "textLength": int((snap.get("counts") or {}).get("textLength") or len(str(snap.get("text") or ""))),
        },
    }
    # Surface in-page collection errors so callers can tell a crash apart from a
    # genuinely empty page instead of treating empty refs/html as clean success.
    if snap.get("refsError"):
        out["refsError"] = snap["refsError"]
    if snap.get("htmlError"):
        out["htmlError"] = snap["htmlError"]
    return {"ok": True, "snapshot": out}
