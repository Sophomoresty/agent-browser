"""Agent-friendly main-Chrome facade on top of the tmwd bridge.

One command, one action. Lease, session, URL sentinel and stale element refs
are managed internally: every tab op re-reads the live URL, and URL_CHANGED or
only read operations may retry. The CLI keeps the working tab id in
STATE_DIR/web.json so separate invocations share one browsing context.

Bridge: ~/.tmwd/tools/tmwd_bridge/cli.py (ga-web-kit). Profile is discovered
per call so a Chrome restart with a new profile id still routes.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import STATE_DIR
from .envelope import emit, make

BRIDGE_CLI = Path.home() / ".tmwd/tools/tmwd_bridge/cli.py"
SESSION = "ab-web"
STATE_FILE = STATE_DIR / "web.json"

RETRYABLE = {"URL_CHANGED", "LEASE_REQUIRED", "INVALID_ARGUMENT", "STALE_REF"}

# Binance risk control invalidates whole sessions when it sees debugger
# automation on its pages. On these hosts default to the content-script path:
# synthetic clicks first, trusted (debugger) clicks only with explicit --trusted.
SENSITIVE_HOSTS = ("binance.com", "bnbstatic.com", "binance.cc")


def _is_sensitive(url: str) -> bool:
    u = (url or "").lower()
    return any(h in u for h in SENSITIVE_HOSTS)


def _state_load() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def _state_save(st: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, indent=1))


def _bridge(tool: str, args: dict[str, Any], timeout: int = 90) -> dict:
    """One bridge call. Returns the full envelope dict."""
    if not BRIDGE_CLI.is_file():
        return {"isError": True, "code": "bridge_missing",
                "message": f"tmwd bridge not installed at {BRIDGE_CLI}"}
    proc = subprocess.run(
        ["python3", str(BRIDGE_CLI), tool, "--session", SESSION,
         "--args", json.dumps(args)],
        capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(proc.stdout)
    except Exception:
        return {"isError": True, "code": "bridge_output",
                "message": (proc.stdout or "")[:200] + (proc.stderr or "")[:200]}


def _profile() -> dict:
    d = _bridge("browser_profiles", {})
    sc = d.get("structuredContent") or {}
    for p in sc.get("profiles", []):
        if p.get("connected") and not p.get("paused"):
            return {"ok": True, "id": p["id"], "name": p.get("name")}
    return {"ok": False, "error": "no connected Chrome profile (load the tmwd extension)"}


def _tabs(pid: str) -> list[dict]:
    d = _bridge("browser_tabs", {"profileId": pid})
    sc = d.get("structuredContent") or {}
    return sc.get("tabs") or []


def _tab_url(pid: str, tab_id: int) -> str | None:
    for t in _tabs(pid):
        if t.get("id") == tab_id:
            return t.get("url")
    return None


def _op(pid: str, tab_id: int, tool: str, args: dict[str, Any],
        wait: float = 0.5, retries: int = 2, timeout: int = 90) -> dict:
    """Only safe reads may be replayed after a bridge failure."""
    if tool not in {"browser_snapshot", "browser_screenshot"}:
        retries = 0
    for attempt in range(retries + 1):
        url = _tab_url(pid, tab_id)
        if url is None:
            return {"isError": True, "code": "tab_gone",
                    "message": f"tab {tab_id} no longer exists"}
        full = {"profileId": pid, "tabId": tab_id, "expectedUrl": url}
        full.update(args)
        d = _bridge(tool, full, timeout=timeout)
        if (d.get("structuredContent") or {}).get("ok") is False:
            return {**d, "isError": True}
        if not d.get("isError"):
            time.sleep(wait)
            return d
        if d.get("code") in RETRYABLE and attempt < retries:
            time.sleep(0.8)
            continue
        return d
    return {"isError": True, "code": "retries_exhausted"}


def _elements(pid: str, tab_id: int) -> list[dict]:
    d = _op(pid, tab_id, "browser_snapshot", {}, wait=0.3)
    sc = d.get("structuredContent") or {}
    return sc.get("elements") or []


def _find(els: list[dict], text: str, tag: str | None) -> dict | None:
    want = text.casefold()
    for e in els:
        if tag and e.get("tag") != tag:
            continue
        hay = " ".join(str(e.get(k) or "") for k in ("name", "placeholder", "ariaLabel"))
        if want in hay.casefold():
            return e
    return None


def _eval_value(d: dict) -> Any:
    sc = d.get("structuredContent") or {}
    v = sc.get("value")
    if isinstance(v, str):
        try:
            return json.loads(v)
        except Exception:
            return v
    return v


def _ctx(st: dict, pid: str) -> tuple[int, None] | tuple[int, str]:
    tab = st.get("tabId")
    if not tab or _tab_url(pid, tab) is None:
        raise RuntimeError("no active web tab; run: agent-browser-cli web open <url>")
    return int(tab), ""


def cmd_web(args) -> int:
    sub = getattr(args, "web_command", "")
    prof = _profile()
    if not prof.get("ok"):
        return emit(make(False, "web", prof.get("error", "no profile"),
                         data={"failure": {"error_class": "no_profile"}}))
    pid = prof["id"]
    st = _state_load()

    if sub == "state":
        tab = st.get("tabId")
        url = _tab_url(pid, tab) if tab else None
        return emit(make(True, "web.state", "ok", data={
            "profile": {"id": pid, "name": prof.get("name")},
            "tabId": tab, "url": url, "session": SESSION}))

    if sub == "open":
        d = _bridge("browser_open", {"profileId": pid, "url": args.url}, )
        sc = d.get("structuredContent") or {}
        if d.get("isError") or not sc.get("id"):
            return emit(make(False, "web.open", "open failed", data=d))
        _state_save({"tabId": sc["id"]})
        time.sleep(2.0)
        url = _tab_url(pid, sc["id"]) or sc.get("url")
        return emit(make(True, "web.open", f"opened tab {sc['id']} (background)", data={
            "tabId": sc["id"], "url": url}))

    if sub == "release":
        tab = st.get("tabId")
        if tab:
            released = _op(pid, int(tab), "browser_release", {})
            if released.get("isError") or (released.get("structuredContent") or {}).get("ok") is False:
                return emit(make(False, "web.release", "release not confirmed", data=released,
                                 failure={"error_class": "release_failed"}))
        _state_save({})
        return emit(make(True, "web.release", "released", data={"tabId": tab}))

    tab, _ = _ctx(st, pid)

    if sub == "read":
        d = _op(pid, tab, "browser_evaluate",
                {"expression": f"document.body.innerText.slice(0,{int(args.chars)})"})
        if d.get("isError") or (d.get("structuredContent") or {}).get("ok") is False:
            return emit(make(False, "web.read", "read failed", data=d, failure={"error_class": "read_failed"}))
        return emit(make(True, "web.read", "ok", data={"text": _eval_value(d), "tabId": tab}))

    if sub == "eval":
        d = _op(pid, tab, "browser_evaluate", {"expression": args.expression})
        if d.get("isError"):
            return emit(make(False, "web.eval", d.get("message", "eval failed"), data=d))
        return emit(make(True, "web.eval", "ok", data={"value": _eval_value(d), "tabId": tab}))

    if sub == "click":
        url = _tab_url(pid, tab) or ""
        sensitive = _is_sensitive(url)
        trusted = bool(getattr(args, "trusted", False))
        if sensitive and not trusted:
            # synthetic click via content script: no debugger attach, no infobar,
            # no risk-control tripwire. Falls through to trusted only on demand.
            expr = ("(function(){const els=[...document.querySelectorAll('button,a,[role=button]')];"
                    f"const want={json.dumps(args.text.casefold())};"
                    "const el=els.find(e=>((e.innerText||'')+' '+(e.getAttribute&&e.getAttribute('aria-label')||'')).trim().toLowerCase().includes(want));"
                    "if(!el) return JSON.stringify({found:false});"
                    "el.click();return JSON.stringify({found:true,tag:el.tagName.toLowerCase(),text:(el.innerText||'').slice(0,40)})})()")
            d = _op(pid, tab, "browser_evaluate", {"expression": expr}, wait=1.2)
            v = _eval_value(d)
            if d.get("isError") or not isinstance(v, dict):
                return emit(make(False, "web.click", "click not confirmed",
                                 failure={"error_class": "click_unconfirmed"}))
            if v.get("found"):
                return emit(make(True, "web.click", f"synthetic-clicked '{args.text}'",
                                 data={"mode": "dom", "detail": v}))
            return emit(make(False, "web.click", f"'{args.text}' not found for DOM click",
                             data={"failure": {"error_class": "element_not_found", "mode": "dom"}}))
        for _ in range(3):
            e = _find(_elements(pid, tab), args.text, args.tag)
            if e:
                d = _op(pid, tab, "browser_click", {"ref": e["ref"]}, wait=1.2)
                if d.get("isError"):
                    return emit(make(False, "web.click", "click not confirmed",
                                     failure={"error_class": "click_unconfirmed"}))
                return emit(make(True, "web.click", f"clicked '{args.text}'",
                                     data={"ref": e["ref"], "tag": e.get("tag"), "mode": "trusted"}))
            time.sleep(0.8)
        return emit(make(False, "web.click", f"element not clickable: '{args.text}'",
                         data={"failure": {"error_class": "element_not_found",
                                           "text": args.text}}))

    if sub == "fill":
        for _ in range(3):
            e = _find(_elements(pid, tab), args.match, "input")
            if e:
                d = _op(pid, tab, "browser_fill", {"ref": e["ref"], "value": args.value})
                if d.get("isError"):
                    return emit(make(False, "web.fill", "fill not confirmed",
                                     failure={"error_class": "fill_unconfirmed"}))
                return emit(make(True, "web.fill", f"filled '{args.match}'", data={"ref": e["ref"]}))
            time.sleep(0.8)
        return emit(make(False, "web.fill", f"input not found: '{args.match}'",
                         data={"failure": {"error_class": "input_not_found"}}))

    if sub == "shot":
        out = Path(args.out).expanduser() if args.out else Path("/tmp/web-shot.png")
        d = _op(pid, tab, "browser_screenshot", {}, timeout=120)
        data_uri = None
        for c in (d.get("content") or []):
            if c.get("type") == "image":
                data_uri = c.get("data")
                break
        if not data_uri:
            return emit(make(False, "web.shot", "no image returned", data=d))
        import base64
        payload = data_uri.split(",", 1)[1] if "," in data_uri[:30] else data_uri
        out.write_bytes(base64.b64decode(payload))
        return emit(make(True, "web.shot", str(out), data={"path": str(out)}))

    return emit(make(False, "web", f"unknown web command: {sub}"))
