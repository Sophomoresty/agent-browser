"""Phase 2 rich `do` actions: upload, select, hover, check, plus the --wait and
--frame modifiers. Kept separate from facade_do.py to stay within the file budget.

Element resolution prefers the ref's cssSelector (from simphtml/look). For frame
actions the selector is resolved inside the target frame's execution context via
a node CDP session (Page.getFrameTree -> isolated-world eval)."""

from __future__ import annotations

import json
import time
from typing import Any

from agent_browser import cdp


def do_upload(port: int, target_id: str, css: str, path_value: str) -> dict[str, Any]:
    """Attach file(s) to the file input identified by the ref's cssSelector.

    Reuses uploads.set_file_input_files (DOM.setFileInputFiles + WSL->Windows
    path conversion + post-set verification)."""
    from agent_browser.uploads import set_file_input_files

    files = [p for p in str(path_value or "").split(",") if p.strip()]
    if not files:
        return {"ok": False, "error": "upload needs a file path: do @eN upload /path/to/file"}
    selector = css or "input[type=file]"
    result = set_file_input_files(port, target_id, files, selector=selector, timeout=20.0)
    if result.get("ok"):
        names = [f.get("name") for f in (result.get("verify", {}).get("files") or [])]
        return {"ok": True, "action": "upload", "tag": "input", "files": names}
    return {"ok": False, "action": "upload", "error": result.get("error", "upload failed"), "details": result}


_SELECT_JS = """
(async (payload) => {
  const {css, value} = payload;
  let e = null;
  if (css) { try { e = document.querySelector(css); } catch(err) {} }
  if (!e) return {ok:false, error:'element_gone'};
  if (e.tagName.toLowerCase() !== 'select') return {ok:false, error:'not_a_select', tag:e.tagName.toLowerCase()};
  const opts = Array.from(e.options);
  let opt = opts.find(o => (o.textContent||'').trim() === value)
         || opts.find(o => (o.textContent||'').trim().toLowerCase().includes(String(value).toLowerCase()))
         || opts.find(o => o.value === value);
  if (!opt) return {ok:false, error:'option_not_found', available: opts.map(o => (o.textContent||'').trim()).slice(0,20)};
  e.value = opt.value;
  opt.selected = true;
  e.dispatchEvent(new Event('input',{bubbles:true}));
  e.dispatchEvent(new Event('change',{bubbles:true}));
  return {ok:true, action:'select', tag:'select', selectedOption:(opt.textContent||'').trim()};
})(__PAYLOAD__)
"""


def do_select(port: int, target_id: str, css: str, value: str) -> dict[str, Any]:
    payload = json.dumps({"css": css, "value": value})
    return _eval_action(port, target_id, _SELECT_JS.replace("__PAYLOAD__", payload))


_CHECK_JS = """
(async (payload) => {
  const {css} = payload;
  let e = null;
  if (css) { try { e = document.querySelector(css); } catch(err) {} }
  if (!e) return {ok:false, error:'element_gone'};
  if (e.type !== 'checkbox' && e.type !== 'radio' && e.getAttribute('role') !== 'checkbox') return {ok:false, error:'not_checkable', type:e.type};
  e.scrollIntoView({block:'center'});
  const was = !!e.checked;
  if (!e.checked) e.click();
  return {ok:true, action:'check', tag:e.tagName.toLowerCase(), wasChecked:was, checked:!!e.checked};
})(__PAYLOAD__)
"""


def do_check(port: int, target_id: str, css: str) -> dict[str, Any]:
    payload = json.dumps({"css": css})
    return _eval_action(port, target_id, _CHECK_JS.replace("__PAYLOAD__", payload))


_RECT_JS = """
(async (payload) => {
  const {css} = payload;
  let e = null;
  if (css) { try { e = document.querySelector(css); } catch(err) {} }
  if (!e) return {ok:false, error:'element_gone'};
  e.scrollIntoView({block:'center'});
  const r = e.getBoundingClientRect();
  return {ok:true, x: r.left + r.width/2, y: r.top + r.height/2, tag:e.tagName.toLowerCase()};
})(__PAYLOAD__)
"""


def do_hover(port: int, target_id: str, css: str) -> dict[str, Any]:
    """Real hover: read the element's live center, then dispatch a CDP
    Input.dispatchMouseEvent mouseMoved there (synthetic mouseover events alone
    don't trigger CSS :hover / native tooltips)."""
    rect = _eval_action(port, target_id, _RECT_JS.replace("__PAYLOAD__", json.dumps({"css": css})))
    if not rect.get("ok"):
        return rect
    move = cdp.tab_cdp_call(
        port,
        target_id,
        "Input.dispatchMouseEvent",
        {"type": "mouseMoved", "x": float(rect["x"]), "y": float(rect["y"])},
        timeout=8.0,
    )
    if not move.get("ok"):
        return {"ok": False, "action": "hover", "error": move.get("error", "dispatch failed")}
    return {"ok": True, "action": "hover", "tag": rect.get("tag"), "x": round(rect["x"]), "y": round(rect["y"])}


def wait_for_ref(port: int, target_id: str, selector: str, *, timeout: float = 10.0) -> bool:
    """Poll querySelector for `selector` until it exists (max timeout)."""
    deadline = time.time() + timeout
    expr = f"Boolean(document.querySelector({json.dumps(selector)}))"
    while time.time() < deadline:
        r = cdp.eval_tab(port, target_id, expr, timeout=5)
        val = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
        if val:
            return True
        time.sleep(0.4)
    return False


def _eval_action(port: int, target_id: str, script: str) -> dict[str, Any]:
    result = cdp.eval_tab(port, target_id, script, timeout=10)
    value_out = (
        result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    )
    if isinstance(value_out, dict):
        return value_out
    return {"ok": False, "error": result.get("error") or "eval failed"}


# PLACEHOLDER_FRAME
# Action JS snippets reused inside a frame's execution context. Each is a function
# body taking (e, value) and returning a result object; the frame runner injects
# the element lookup around them.
_FRAME_ACTION_BODY = {
    "click": "e.click(); return {ok:true, action:'click', tag:e.tagName.toLowerCase()};",
    "fill": "e.focus(); e.value = value || ''; e.dispatchEvent(new Event('input',{bubbles:true})); e.dispatchEvent(new Event('change',{bubbles:true})); return {ok:true, action:'fill', tag:e.tagName.toLowerCase()};",
    "type": "e.focus(); e.value = value || ''; e.dispatchEvent(new Event('input',{bubbles:true})); e.dispatchEvent(new Event('change',{bubbles:true})); return {ok:true, action:'type', tag:e.tagName.toLowerCase()};",
    "press": "e.focus(); e.dispatchEvent(new KeyboardEvent('keydown',{key:value||'Enter',bubbles:true})); e.dispatchEvent(new KeyboardEvent('keyup',{key:value||'Enter',bubbles:true})); return {ok:true, action:'press', key:value||'Enter'};",
    "get": "return {ok:true, action:'get', text:(e.innerText||e.value||'').trim().slice(0,500), href:e.href||null, tag:e.tagName.toLowerCase()};",
    "check": "if (!e.checked) e.click(); return {ok:true, action:'check', checked:!!e.checked, tag:e.tagName.toLowerCase()};",
}


def _eval_value(resp: dict[str, Any] | None) -> Any:
    if not resp or not resp.get("ok"):
        return None
    result = ((resp.get("response") or {}).get("result") or {}).get("result") or {}
    if isinstance(result, dict):
        return result.get("value")
    return None


def _oopif_tab(port: int, parent_tid: str, frame_selector: str) -> dict[str, Any] | None:
    """Match a cross-origin iframe CDP target (Stripe/hCaptcha OOPIF).

    Same-origin frames stay on the isolated-world path. OOPIF has no
    createIsolatedWorld on the parent session (No frame for given id found)."""
    js = (
        "(() => { const e = document.querySelector("
        + json.dumps(frame_selector)
        + "); if (!e) return null; return {src: e.src||'', title: e.title||'', name: e.name||''}; })()"
    )
    info = _eval_value(cdp.eval_tab(port, parent_tid, js))
    if not isinstance(info, dict):
        return None
    src = str(info.get("src") or "").split("#")[0]
    title = str(info.get("title") or "")
    name = str(info.get("name") or "")
    fallback = None
    for tab in cdp.tabs(port):
        if tab.get("type") not in ("iframe", "page") or tab.get("id") == parent_tid:
            continue
        url = str(tab.get("url") or "")
        tab_title = str(tab.get("title") or "")
        url_base = url.split("#")[0]
        if src and (url.startswith(src) or src.startswith(url_base) or src in url or url_base in src):
            return tab
        if title and (title == tab_title or title in tab_title or title in url):
            fallback = fallback or tab
        if name and name in url:
            fallback = fallback or tab
    return fallback


def do_in_frame(
    port: int, target_id: str, frame_selector: str, css: str, action: str, value: str | None, *, timeout: float = 12.0
) -> dict[str, Any]:
    """Run an action inside the iframe matched by `frame_selector` on the page.

    Cross-origin OOPIF (Stripe Payment Element): attach the iframe CDP target
    from /json/list and evaluate there. Same-origin: isolated-world on the parent
    session via DOM.describeNode + Page.createIsolatedWorld."""
    body = _FRAME_ACTION_BODY.get(action)
    if not body:
        return {"ok": False, "error": f"unsupported frame action: {action}", "supported": list(_FRAME_ACTION_BODY)}
    oopif = _oopif_tab(port, target_id, frame_selector)
    if oopif and oopif.get("id"):
        expr = (
            "(()=>{const e=document.querySelector("
            + json.dumps(css)
            + ");if(!e)return {ok:false,error:'element_gone_in_frame'};const value="
            + json.dumps(value)
            + ";e.scrollIntoView({block:'center'});"
            + body
            + "})()"
        )
        resp = cdp.eval_tab(port, str(oopif["id"]), expr, timeout=timeout)
        val = _eval_value(resp)
        if isinstance(val, dict):
            return {**val, "frameTargetId": oopif.get("id"), "via": "oopif"}
        return {"ok": False, "error": "oopif_eval_failed", "detail": resp, "frameTargetId": oopif.get("id")}
    tab = next((t for t in cdp.tabs(port) if t.get("id") == target_id), None)
    if not tab or not tab.get("webSocketDebuggerUrl"):
        return {"ok": False, "error": "tab_not_found", "targetId": target_id}
    spec = {
        "frameSelector": frame_selector,
        "css": css,
        "value": value,
        "actionBody": body,
        "timeoutMs": int(timeout * 1000),
    }
    # Same-origin frames: multi-step CDP (getFrameTree -> createIsolatedWorld).
    return _run_frame_node(tab["webSocketDebuggerUrl"], spec, timeout=timeout)


def _run_frame_node(ws_url: str, spec: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    import subprocess

    script = r"""
const WebSocket = require('ws');
const wsUrl = process.argv[1];
const spec = JSON.parse(process.argv[2]);
let id = 0; const pending = new Map();
const ws = new WebSocket(wsUrl);
function call(method, params={}) {
  const cid = ++id;
  ws.send(JSON.stringify({id:cid, method, params}));
  return new Promise((resolve, reject) => {
    pending.set(cid, {resolve, reject});
    setTimeout(() => { if (pending.has(cid)) { pending.delete(cid); reject(new Error(method+' timeout')); } }, spec.timeoutMs);
  });
}
function out(p, code=0){ console.log(JSON.stringify(p)); ws.close(); setTimeout(()=>process.exit(code), 20); }
ws.on('message', d => { let m; try { m = JSON.parse(String(d)); } catch { return; } if (!m.id || !pending.has(m.id)) return; const {resolve, reject} = pending.get(m.id); pending.delete(m.id); if (m.error) reject(new Error(JSON.stringify(m.error))); else resolve(m.result||{}); });
ws.on('error', e => out({ok:false, error:'websocket_error', detail:String(e)}, 1));
ws.on('open', async () => {
  try {
    await call('Page.enable');
    // find the iframe element node
    const root = await call('DOM.getDocument', {depth:0});
    const q = await call('DOM.querySelector', {nodeId: root.root.nodeId, selector: spec.frameSelector});
    if (!q.nodeId) return out({ok:false, error:'frame_not_found', frameSelector:spec.frameSelector});
    const desc = await call('DOM.describeNode', {nodeId:q.nodeId});
    const frameId = desc.node && desc.node.frameId;
    if (!frameId) return out({ok:false, error:'frame_has_no_context', frameSelector:spec.frameSelector});
    const world = await call('Page.createIsolatedWorld', {frameId, worldName:'ab_frame'});
    const ctxId = world.executionContextId;
    const expr = '(()=>{const e=document.querySelector('+JSON.stringify(spec.css)+');if(!e)return {ok:false,error:"element_gone_in_frame"};const value='+JSON.stringify(spec.value)+';e.scrollIntoView({block:"center"});'+spec.actionBody+'})()';
    const r = await call('Runtime.evaluate', {expression:expr, contextId:ctxId, returnByValue:true, awaitPromise:true});
    const v = r.result && r.result.value;
    if (r.exceptionDetails) return out({ok:false, error:'frame_eval_error', detail:String((r.exceptionDetails.exception||{}).description||r.exceptionDetails.text)});
    return out(v || {ok:false, error:'no_value'});
  } catch (e) { return out({ok:false, error:'frame_action_failed', detail:String(e)}, 0); }
});
setTimeout(() => out({ok:false, error:'frame_timeout'}, 1), spec.timeoutMs + 3000);
"""
    try:
        from agent_browser.node_runtime import node_env

        proc = subprocess.run(
            ["node", "-e", script, ws_url, json.dumps(spec)],
            capture_output=True,
            text=True,
            timeout=timeout + 6,
            env=node_env(),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "frame_node_timeout"}
    raw = (proc.stdout or "").strip()
    try:
        return json.loads(raw.splitlines()[-1]) if raw else {"ok": False, "error": "frame_no_output", "stderr": proc.stderr[:500]}
    except Exception as exc:
        return {"ok": False, "error": f"frame_non_json: {exc}", "stdout": raw[:500], "stderr": proc.stderr[:500]}

