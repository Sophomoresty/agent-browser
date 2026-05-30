from __future__ import annotations

import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request

from agent_browser import cdp
from agent_browser.commands.page import dom_signature, page_snapshot, select_tab, spa_degrade_hint, wait_ready
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, make
from agent_browser.state import append_event, events_since, read_refs


def _build_filter_opts(args) -> dict | None:
    interactive_only = getattr(args, "interactive_only", False)
    compact_ax = getattr(args, "compact_ax", False)
    depth = int(getattr(args, "depth", 0) or 0)
    selector = str(getattr(args, "selector", "") or "")
    include_urls = getattr(args, "include_urls", False)
    if not any([interactive_only, compact_ax, depth, selector, include_urls]):
        return None
    return {
        "interactive_only": interactive_only,
        "compact": compact_ax,
        "max_depth": depth,
        "selector": selector,
        "include_urls": include_urls,
    }


def _normalize_camofox_snapshot(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict):
        return {"raw": raw, "text": "", "refs": [], "counts": {"refs": 0, "textLength": 0}}
    text = str(raw.get("snapshot") or raw.get("text") or "")
    refs = []
    for line in text.splitlines():
        if "[e" not in line:
            continue
        try:
            ref = "@e" + line.split("[e", 1)[1].split("]", 1)[0].strip()
        except Exception:
            continue
        refs.append({"ref": ref, "text": line.strip()[:240], "source": "camofox-snapshot"})
    return {
        "url": raw.get("url"),
        "title": raw.get("title") or "",
        "readyState": raw.get("readyState") or "unknown",
        "text": text,
        "refs": refs,
        "counts": {
            "refs": int(raw.get("refsCount") or len(refs)),
            "textLength": int(raw.get("totalChars") or len(text)),
        },
        "truncated": bool(raw.get("truncated")),
        "raw": raw,
    }


def _camofox_request(
    method: str, path: str, payload: dict[str, object] | None = None, timeout: float = 20.0
) -> dict[str, object]:
    url = f"http://127.0.0.1:9377{path}"
    data = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {
                "ok": True,
                "status": resp.status,
                "data": json.loads(resp.read().decode("utf-8", errors="replace")),
            }
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        return {"ok": False, "status": exc.code, "error": text[:1000]}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _camofox_open_and_scan(args: argparse.Namespace) -> int:
    start = subprocess.run(["camofox-start", "status"], capture_output=True, text=True, timeout=8)
    status = {}
    try:
        status = json.loads(start.stdout or "{}")
    except Exception:
        status = {"ok": False, "stdout": (start.stdout or "")[:500], "stderr": (start.stderr or "")[:500]}
    if not status.get("ok"):
        doctor = subprocess.run(["camofox-start", "doctor"], capture_output=True, text=True, timeout=8)
        try:
            status["doctor"] = json.loads(doctor.stdout or "{}")
        except Exception:
            pass
        return emit(
            make(
                False,
                "open-and-scan",
                "camofox engine not ready",
                data={"engine": "camofox", "status": status},
                failure={
                    "error_class": "engine_not_ready",
                    "symptoms": ["camofox health endpoint unavailable"],
                    "recovery": {"command": "camofox-start start"},
                },
            ),
            compact=args.compact,
        )
    user_id = "agent-browser"
    session = "default"
    created = _camofox_request(
        "POST",
        "/tabs",
        {"userId": user_id, "sessionKey": session, "url": getattr(args, "url", "")},
        timeout=float(getattr(args, "timeout", 20.0)),
    )
    if not created.get("ok"):
        return emit(
            make(
                False,
                "open-and-scan",
                "camofox tab create failed",
                data={"engine": "camofox", "create": created, "status": status},
                failure={
                    "error_class": "engine_tab_failed",
                    "symptoms": [str(created.get("error") or "tab create failed")],
                    "recovery": {"command": "camofox-start doctor"},
                },
            ),
            compact=args.compact,
        )
    tab_id = ((created.get("data") or {}) if isinstance(created.get("data"), dict) else {}).get("tabId")
    snapshot = (
        _camofox_request(
            "GET", f"/tabs/{tab_id}/snapshot?userId={user_id}", timeout=float(getattr(args, "timeout", 20.0))
        )
        if tab_id
        else {"ok": False, "error": "missing tabId"}
    )
    ok = bool(snapshot.get("ok"))
    data = {
        "engine": "camofox",
        "tabId": tab_id,
        "url": ((created.get("data") or {}) if isinstance(created.get("data"), dict) else {}).get("url"),
        "snapshot": _normalize_camofox_snapshot(snapshot.get("data")),
        "status": status,
    }
    return emit(
        make(
            ok,
            "open-and-scan",
            "camofox page observed" if ok else "camofox snapshot failed",
            data=data,
            failure=None
            if ok
            else {
                "error_class": "engine_snapshot_failed",
                "symptoms": [str(snapshot.get("error") or "snapshot failed")],
                "recovery": {"command": "camofox-start status"},
            },
        ),
        compact=args.compact,
    )


def cmd_observe(args: argparse.Namespace) -> int:
    phase = getattr(args, "command", "observe")
    engine = str(getattr(args, "engine", "chrome") or "chrome")
    if phase == "open-and-scan" and engine == "camofox":
        proc = subprocess.run(["bash", "-lc", "command -v camofox-start"], capture_output=True, text=True)
        if proc.returncode != 0:
            return emit(
                make(
                    False,
                    phase,
                    "camofox engine unavailable",
                    data={"engine": engine},
                    failure={
                        "error_class": "engine_unavailable",
                        "symptoms": ["camofox-start not found in PATH"],
                        "recovery": {"command": "agent-browser-cli open-and-scan <url> --engine chrome --compact"},
                    },
                ),
                compact=args.compact,
            )
        return _camofox_open_and_scan(args)
    if phase == "open-and-scan":
        selected = select_tab(args.port, url=getattr(args, "url", None), open_new=False)
    else:
        selected = select_tab(
            args.port,
            url=getattr(args, "url", None),
            target_id=getattr(args, "target_id", None),
            open_new=bool(getattr(args, "open_new", False)),
        )
    if not selected.get("ok"):
        return emit(
            make(
                False,
                phase,
                "tab not found",
                data=selected,
                failure={
                    "error_class": "tab_no_match",
                    "symptoms": [selected.get("error", "")],
                    "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"},
                },
            ),
            compact=args.compact,
        )
    tab = selected["tab"]
    if phase in {"open-and-scan", "observe"} and getattr(args, "url", None):
        wait_ready(
            args.port,
            tab["id"],
            timeout=min(float(getattr(args, "timeout", 10.0)), 20.0),
            expected_url=getattr(args, "url", None),
        )
    since = int(getattr(args, "since", 0) or 0)
    if since:
        ev = events_since(since)
        return emit(
            make(
                True,
                phase,
                "events listed since seq",
                data={"since": since, "count": len(ev), "events": ev[: int(getattr(args, "limit", 30) or 30)]},
            ),
            compact=args.compact,
        )
    if phase == "page-fetch":
        fetch_url = getattr(args, "fetch_url", None) or getattr(args, "url", None)
        page_url = getattr(args, "page_url", None)
        max_chars = max(1, int(getattr(args, "max_chars", 20000) or 20000))
        if page_url:
            selected = select_tab(args.port, url=page_url)
            tab = selected.get("tab") or tab
        expr = f"fetch({json.dumps(fetch_url)}, {{credentials:'include'}}).then(async r => ({{ok:r.ok,status:r.status,url:r.url,headers:Object.fromEntries(r.headers.entries()),text:(await r.text()).slice(0,{max_chars})}}))"
        result = cdp.eval_tab(args.port, tab["id"], expr, timeout=getattr(args, "timeout", 20.0))
        value = (
            result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
        )
        seq = append_event("page.fetch", {"targetId": tab.get("id"), "url": fetch_url, "ok": bool(value)})
        return emit(
            make(
                bool(value),
                "page-fetch",
                "page fetch completed" if value else "page fetch failed",
                data={
                    "targetId": tab.get("id"),
                    "pageUrl": tab.get("url"),
                    "request": fetch_url,
                    "response": value,
                    "seq": seq,
                    "raw": None if value else result,
                },
                failure=None
                if value
                else {
                    "error_class": "page_fetch_failed",
                    "symptoms": [result.get("error", "")],
                    "recovery": {"command": "agent-browser-cli observe --compact"},
                },
            ),
            compact=args.compact,
        )
    snapshot = page_snapshot(
        args.port,
        tab["id"],
        mode=getattr(args, "mode", "all"),
        limit=getattr(args, "limit", 30),
        offset=getattr(args, "offset", 0),
        filter_opts=_build_filter_opts(args),
    )
    ok = bool(snapshot.get("ok"))
    snap = snapshot.get("snapshot") or {}
    degrade = spa_degrade_hint(snap) if ok and phase == "open-and-scan" else None
    data = {
        "targetId": tab.get("id"),
        "owned": selected.get("owned", False),
        "matched": selected.get("matched"),
        "snapshot": snap,
        "degraded": bool(degrade),
        "degrade": degrade,
        "seq": snapshot.get("seq"),
        "raw": None if ok else snapshot,
    }
    next_command = (degrade or {}).get("next_command") or (
        "agent-browser-cli observe --mode refs --compact" if ok and getattr(args, "mode", "all") != "refs" else None
    )
    return emit(
        make(
            ok,
            phase,
            "page observed" if ok else "observe failed",
            data=data,
            artifacts=snapshot.get("artifacts") or [],
            next_command=next_command,
            failure=None
            if ok
            else {
                "error_class": "observe_failed",
                "symptoms": [snapshot.get("error", "")],
                "recovery": {"command": "agent-browser-cli bridge-up --compact"},
            },
        ),
        compact=args.compact,
    )


def cmd_wait_page(args: argparse.Namespace) -> int:
    selected = select_tab(args.port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None))
    if not selected.get("ok"):
        return emit(
            make(
                False,
                "wait-page",
                "tab not found",
                data=selected,
                failure={
                    "error_class": "tab_no_match",
                    "symptoms": [selected.get("error", "")],
                    "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"},
                },
            ),
            compact=args.compact,
        )
    tab = selected["tab"]
    deadline = time.time() + getattr(args, "timeout", 20.0)
    until = getattr(args, "until", "load")
    value = getattr(args, "value", None)
    last = None
    while time.time() < deadline:
        if until == "load":
            expr = "document.readyState"
        elif until == "selector":
            expr = f"Boolean(document.querySelector({json.dumps(value or '')}))"
        elif until == "text":
            expr = f"Boolean((document.body && document.body.innerText || '').includes({json.dumps(value or '')}))"
        elif until in ("idle", "network-idle"):
            # Real network-idle (shared with `ab wait idle`): wait for no in-flight
            # fetch/XHR and a quiet resource-timing window, not a blind sleep.
            from agent_browser.facade import _network_idle

            deadline = time.time() + float(getattr(args, "timeout", 15.0) or 15.0)
            ok = _network_idle(args.port, tab["id"], quiet_needed=0.6, deadline=deadline)
            return emit(
                make(
                    ok,
                    "wait-page",
                    "wait satisfied: network-idle" if ok else "wait timeout: network-idle",
                    data={"targetId": tab.get("id"), "until": until},
                ),
                compact=args.compact,
            )
        else:
            return emit(
                make(False, "wait-page", f"unknown wait condition: {until}", data={"until": until}),
                compact=args.compact,
            )
        r = cdp.eval_tab(args.port, tab["id"], expr, timeout=5)
        last = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
        if (until == "load" and last in {"interactive", "complete"}) or (until != "load" and last):
            return emit(
                make(
                    True,
                    "wait-page",
                    f"wait satisfied: {until}",
                    data={"targetId": tab.get("id"), "until": until, "value": last if until == "load" else value},
                ),
                compact=args.compact,
            )
        time.sleep(0.4)
    return emit(
        make(
            False,
            "wait-page",
            f"wait timeout: {until}",
            data={"targetId": tab.get("id"), "until": until, "value": value, "last": last},
            failure={
                "error_class": "wait_timeout",
                "symptoms": [f"condition not met before {getattr(args, 'timeout', 20.0)}s"],
                "recovery": {"command": "agent-browser-cli observe --compact"},
            },
        ),
        compact=args.compact,
    )


def cmd_act(args: argparse.Namespace) -> int:
    refs_state = read_refs()
    ref = getattr(args, "ref", None)
    action = getattr(args, "action", None) or getattr(args, "positional_action", None)
    target_id = refs_state.get("targetId")
    refs = refs_state.get("refs") if isinstance(refs_state.get("refs"), list) else []
    if not action or not ref or not target_id:
        return emit(
            make(
                False,
                "act",
                "act needs action, ref, and fresh refs",
                data={"action": action, "ref": ref, "refsAvailable": bool(refs)},
                failure={
                    "error_class": "action_needs_ref",
                    "symptoms": ["run observe --mode refs before act"],
                    "recovery": {"command": "agent-browser-cli observe --mode refs --compact"},
                },
            ),
            compact=args.compact,
        )
    try:
        idx = int(str(ref).lstrip("@e")) - 1
    except Exception:
        idx = -1
    if idx < 0 or idx >= len(refs):
        return emit(
            make(
                False,
                "act",
                "ref not found",
                data={"action": action, "ref": ref, "refCount": len(refs)},
                failure={
                    "error_class": "ref_not_found",
                    "symptoms": ["ref does not exist in latest observe refs"],
                    "recovery": {"command": "agent-browser-cli observe --mode refs --compact"},
                },
            ),
            compact=args.compact,
        )
    expected = refs[idx] if idx < len(refs) else {}
    stale_check = cdp.eval_tab(
        BRIDGE_PORT,
        target_id,
        f"""(() => {{ const visible = (e) => {{ const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0; }}; const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick],[tabindex]')).filter(visible).slice(0,160); const e = nodes[{idx}]; if (!e) return {{stale:true, reason:'element_gone'}}; const tag = e.tagName.toLowerCase(); const text = (e.innerText||e.value||e.getAttribute('aria-label')||'').trim().replace(/\\s+/g,' ').slice(0,160); return {{stale:false, tag, text}}; }})()""",
        timeout=5,
    )
    stale_val = (
        stale_check.get("response", {}).get("result", {}).get("result", {}).get("value")
        if stale_check.get("ok")
        else None
    )
    if isinstance(stale_val, dict) and stale_val.get("stale"):
        return emit(
            make(
                False,
                "act",
                f"stale ref: {ref} — element no longer exists",
                data={
                    "ref": ref,
                    "reason": stale_val.get("reason"),
                    "expected_tag": expected.get("tag"),
                    "expected_text": (expected.get("text") or "")[:60],
                },
                failure={
                    "error_class": "stale_ref",
                    "symptoms": ["DOM changed since last observe"],
                    "recovery": {"command": "agent-browser-cli observe --mode refs --compact"},
                },
            ),
            compact=args.compact,
        )
    before = (
        page_snapshot(BRIDGE_PORT, target_id, mode="all", limit=10).get("snapshot")
        if getattr(args, "monitor", False)
        else None
    )
    payload = json.dumps({"idx": idx, "action": action, "value": getattr(args, "value", None)})
    script = f"""
(async (payload) => {{
  const {{idx, action, value}} = payload;
  const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick],[tabindex]')).filter(e=>{{const s=getComputedStyle(e),r=e.getBoundingClientRect();return s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;}}).slice(0, 160);
  const e = nodes[idx]; if (!e) return {{ok:false, error:'ref_not_found'}}; e.scrollIntoView({{block:'center', inline:'center'}});
  if (action === 'click') {{ e.click(); return {{ok:true, action, tag:e.tagName.toLowerCase(), url:location.href}}; }}
  if (action === 'fill' || action === 'type') {{ if (!('value' in e)) return {{ok:false, error:'not_fillable', tag:e.tagName.toLowerCase()}}; e.focus(); e.value = value || ''; e.dispatchEvent(new Event('input', {{bubbles:true}})); e.dispatchEvent(new Event('change', {{bubbles:true}})); return {{ok:true, action, tag:e.tagName.toLowerCase(), valueLength:String(value || '').length}}; }}
  if (action === 'press') {{ e.focus(); e.dispatchEvent(new KeyboardEvent('keydown', {{key:value || 'Enter', bubbles:true}})); e.dispatchEvent(new KeyboardEvent('keyup', {{key:value || 'Enter', bubbles:true}})); return {{ok:true, action, key:value || 'Enter'}}; }}
  if (action === 'scroll') {{ e.scrollIntoView({{block:'center', inline:'center'}}); return {{ok:true, action, tag:e.tagName.toLowerCase()}}; }}
  if (action === 'get') return {{ok:true, action, text:(e.innerText || e.value || '').trim(), href:e.href || null, tag:e.tagName.toLowerCase()}};
  return {{ok:false, error:'unsupported_action', supported:['click','fill','type','press','scroll','get']}};
}})({payload})
"""
    result = cdp.eval_tab(BRIDGE_PORT, target_id, script, timeout=10)
    data = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    ok = isinstance(data, dict) and data.get("ok") is True
    after = (
        page_snapshot(BRIDGE_PORT, target_id, mode="all", limit=10).get("snapshot")
        if getattr(args, "monitor", False)
        else None
    )
    changes = None
    if getattr(args, "monitor", False):
        b = dom_signature(before)
        a = dom_signature(after)
        changes = {
            "url_changed": b.get("url") != a.get("url"),
            "element_delta": int(a.get("refs") or 0) - int(b.get("refs") or 0),
            "visible_delta": int(a.get("textLength") or 0) - int(b.get("textLength") or 0),
            "before": b,
            "after": a,
            "new_requests_since": [],
        }
    seq = append_event("act", {"targetId": target_id, "ref": ref, "action": action, "ok": ok})
    return emit(
        make(
            ok,
            "act",
            "action executed" if ok else "action failed",
            data={
                "targetId": target_id,
                "ref": ref,
                "action": action,
                "result": data,
                "changes": changes,
                "seq_before": seq - 1,
                "seq_after": seq,
                "next_query": f"agent-browser-cli observe --since {seq - 1} --compact",
                "raw": None if data else result,
            },
            failure=None
            if ok
            else {
                "error_class": (data or {}).get("error") if isinstance(data, dict) else "action_failed",
                "symptoms": [
                    str((data or result).get("error", "")) if isinstance(data or result, dict) else "action failed"
                ],
                "recovery": {"command": "agent-browser-cli observe --mode refs --compact"},
            },
        ),
        compact=args.compact,
    )
