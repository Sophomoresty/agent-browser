# Derived from GenericAgent (MIT License)
# Copyright (c) 2025 lsdefine
# Adapted for agent-browser-cli CDP integration
#
# Python wrapper for change_monitor.js: inject the monitor, start a baseline
# before an action, then diff after it to report {added, removed, modified,
# transients}. Used by `do` (default on) and `eval --monitor` (opt in).

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_browser import cdp

_MON_PATH = Path(__file__).with_name("change_monitor.js")
_MON_JS: str | None = None
_MON_TIMEOUT = 10.0


def _load_monitor_js() -> str:
    global _MON_JS
    if _MON_JS is None:
        _MON_JS = _MON_PATH.read_text(encoding="utf-8")
    return _MON_JS


def _eval(port: int, target_id: str, expr: str, *, timeout: float) -> dict[str, Any]:
    """Eval via the standard cdp.eval_tab fast path (websocket pool when available).

    The monitor scripts are small and quick, so unlike simphtml they don't need a
    dedicated long-budget node call — using the pooled path keeps `do --monitor`
    snappy (no per-call node subprocess spawn)."""
    res = cdp.eval_tab(port, target_id, expr, timeout=timeout)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "cdp eval failed"}
    rr = res.get("response", {}).get("result", {})
    if rr.get("exceptionDetails"):
        exc = rr["exceptionDetails"]
        detail = exc.get("exception") or {}
        return {"ok": False, "error": str(detail.get("description") or exc.get("text") or exc)[:300]}
    return {"ok": True, "value": rr.get("result", {}).get("value")}


def start_monitor(port: int, target_id: str, *, interval_ms: int = 400) -> bool:
    """Inject change_monitor.js and snapshot the baseline. Returns True only when
    the monitor actually started (its _state exists), not merely that the eval ran."""
    inject = _load_monitor_js()
    expr = (
        f"{inject}\n;(window.__ab_mon ? (window.__ab_mon.start({interval_ms}), Boolean(window.__ab_mon._state)) : false)"
    )
    res = _eval(port, target_id, expr, timeout=_MON_TIMEOUT)
    return bool(res.get("ok") and res.get("value") is True)


def diff_monitor(port: int, target_id: str) -> dict[str, Any]:
    """Diff the DOM against the started baseline. Returns the change report or an
    honest {ok: False, error} — never a fabricated empty diff."""
    expr = "(window.__ab_mon && window.__ab_mon.diff()) || JSON.stringify({ok:false,error:'monitor_missing'})"
    res = _eval(port, target_id, expr, timeout=_MON_TIMEOUT)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "diff eval failed")}
    raw = res.get("value")
    if not isinstance(raw, str):
        return {"ok": False, "error": "monitor returned non-string"}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"monitor non-json: {exc}"}
    return parsed


def is_empty_change(changes: dict[str, Any] | None) -> bool:
    """True when the monitor reported no DOM change (so callers don't claim a
    change that didn't happen)."""
    if not isinstance(changes, dict) or not changes.get("ok"):
        return True
    counts = changes.get("counts") or {}
    return not any(int(counts.get(k) or 0) for k in ("added", "removed", "modified", "transients"))


def format_changes_report(changes: dict[str, Any] | None) -> str:
    """One-line agent-facing summary of a monitor diff."""
    if not isinstance(changes, dict) or not changes.get("ok"):
        return ""
    if is_empty_change(changes):
        return "changes: none"
    c = changes.get("counts") or {}
    parts = []
    for key, label in (("added", "+"), ("removed", "-"), ("modified", "~")):
        n = int(c.get(key) or 0)
        if n:
            parts.append(f"{label}{n}")
    samples = []
    for item in (changes.get("added") or [])[:3]:
        txt = (item.get("text") or "").strip()
        if txt:
            samples.append(f'+"{txt[:40]}"')
    trans = changes.get("transients") or []
    head = "changes: " + " ".join(parts) if parts else "changes:"
    if trans:
        head += f" | transient: {len(trans)}"
    if samples:
        head += " | " + " ".join(samples)
    return head
