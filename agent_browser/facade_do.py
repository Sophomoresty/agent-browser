"""Facade `do` command: run a single ref action or a JSON batch on the sticky tab."""

from __future__ import annotations

import argparse
import json
from typing import Any

from agent_browser import cdp
from agent_browser.auto_recover import ensure_tab
from agent_browser.commands.page import dom_signature, page_snapshot
from agent_browser.envelope import emit, make
from agent_browser.state import append_event, read_refs

KNOWN_ACTIONS = ("click", "fill", "type", "press", "scroll", "get", "select", "hover", "check", "upload")


def _binding_error(port: int, binding: dict, state: dict | None = None) -> str:
    """Treat refs as data, never as permission to switch to another tab."""
    target_id = binding["tab"]["id"]
    if state and (state.get("targetId") != target_id or state.get("port", port) != port):
        return "refs_target_mismatch"
    lease = binding.get("lease")
    if lease is not None:
        from agent_browser.target_lifecycle import target_ownership

        current = target_ownership(target_id, port=port)
        if not current.get("ok"):
            return current.get("error") or "target_lease_invalid"
        if not lease.get("leaseId") or current["lease"].get("leaseId") != lease["leaseId"]:
            return "target_lease_changed"
    return ""


def cmd_do(args: argparse.Namespace) -> int:
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("do", route, args)
    port, label = route["port"], route.get("live_label")
    if getattr(args, "batch", None):
        if label:
            return emit(make(False, "do", "--batch not supported with --label"))
        return _cmd_do_batch(args, port)
    ref = getattr(args, "ref", "") or ""
    action = getattr(args, "action", "") or "click"
    ref, action, value = _normalize_ref_action(
        ref,
        action,
        value=getattr(args, "value", None),
        positional_value=getattr(args, "positional_value", None),
    )

    if label:
        return _cmd_do_label(args, label, ref, action, value)

    tab_result = ensure_tab(port, target_id=args.tab) if getattr(args, "tab", None) else ensure_tab(port)
    if not tab_result["ok"]:
        return emit(make(False, "do", "no tab available", data=tab_result))

    target_id = tab_result["tab"]["id"]
    refs_state = read_refs(port=port)
    mismatch = _binding_error(port, tab_result, refs_state)
    if mismatch:
        return emit(make(False, "do", mismatch, data={"targetId": target_id},
                         failure={"stage": "binding", "error_class": mismatch}))
    refs = refs_state.get("refs", []) if isinstance(refs_state.get("refs"), list) else []
    frame = getattr(args, "frame", None)

    if not ref:
        return emit(make(False, "do", "ref required"))

    # --frame mode: in-frame elements have no @eN refs (simphtml doesn't pierce
    # iframes), so the positional `ref` is a raw CSS selector resolved inside the
    # frame. Skip the top-level ref lookup entirely.
    if frame:
        result = _dispatch_action(port, target_id, {"cssSelector": ref, "ref": ref}, action, value, refs, frame=frame)
        append_event("do", {"ref": ref, "action": action, "frame": frame, "ok": result.get("ok")})
        return emit(
            make(
                result.get("ok", False),
                "do",
                "action done" if result.get("ok") else "action failed",
                data={"ref": ref, "action": action, "frame": frame, "result": result},
            ),
        )

    try:
        idx = int(str(ref).lstrip("@e")) - 1
    except ValueError:
        return emit(make(False, "do", f"invalid ref: {ref}"))

    if idx < 0 or idx >= len(refs):
        return emit(make(False, "do", "ref not found", data={"ref": ref, "available": len(refs)}))

    # --monitor (default on for do): snapshot a structural baseline before the
    # action so we can report exactly what changed in the DOM afterwards. When the
    # monitor is on it supersedes the coarse before/after page_snapshot signature,
    # so we skip those heavier snapshots entirely for speed.
    monitor_on = getattr(args, "monitor", True)
    before = {}
    if monitor_on:
        from agent_browser.monitor import start_monitor

        monitor_on = start_monitor(port, target_id)
    if not monitor_on:
        before = dom_signature(page_snapshot(port, target_id, mode="all", limit=10, write_state=False).get("snapshot"))

    ref_obj = refs[idx] if isinstance(refs[idx], dict) else {}
    result = _dispatch_action(port, target_id, ref_obj, action, value, refs, frame=None)

    # --wait "@eM" or "selector": after the action, wait for the target to appear.
    wait_target = getattr(args, "wait", None)
    wait_info = None
    if wait_target and result.get("ok"):
        from agent_browser.do_actions import wait_for_ref

        sel = _wait_selector(wait_target, refs)
        satisfied = wait_for_ref(port, target_id, sel, timeout=10.0)
        wait_info = {"target": wait_target, "selector": sel, "satisfied": satisfied}
    timed_out = wait_info is not None and not wait_info["satisfied"]

    monitor_changes = None
    if monitor_on:
        from agent_browser.monitor import diff_monitor

        report = diff_monitor(port, target_id)
        if report.get("ok"):
            monitor_changes = report

    # The precise monitor diff supersedes the coarse signature delta; only take the
    # extra after-snapshot when monitoring is unavailable.
    if monitor_changes is not None:
        counts = monitor_changes.get("counts") or {}
        changes = {
            "element_delta": int(counts.get("added") or 0) - int(counts.get("removed") or 0),
            "transient_count": int(counts.get("transients") or 0),
        }
    else:
        after = dom_signature(page_snapshot(port, target_id, mode="all", limit=10, write_state=False).get("snapshot"))
        changes = {
            "url_changed": before.get("url") != after.get("url"),
            "element_delta": int(after.get("refs") or 0) - int(before.get("refs") or 0),
            "visible_delta": int(after.get("textLength") or 0) - int(before.get("textLength") or 0),
        }

    ok = bool(result.get("ok")) and not timed_out
    append_event("do", {"ref": ref, "action": action, "ok": ok})

    return emit(
        make(
            ok,
            "do",
            "action completed but wait timed out" if timed_out else "action done" if ok else "action failed",
            failure=({"stage": "wait", "error_class": "wait_timeout"} if timed_out else
                     {"stage": "do", "error_class": result.get("error") or "action_failed"} if not ok else None),
            data={
                "ref": ref,
                "action": action,
                "result": result,
                "changes": changes,
                **({"monitorChanges": monitor_changes} if monitor_changes is not None else {}),
                **({"wait": wait_info} if wait_info is not None else {}),
            },
        ),
    )


def _normalize_ref_action(ref: Any, action: Any, *, value: Any = None, positional_value: Any = None) -> tuple[str, str, Any]:
    """Normalize CLI action order and optional third positional value.

    Accept both `do @e1 press Enter` and `do press @e1 Enter`, while keeping
    `--value` authoritative when both forms are supplied.
    """
    ref_s = str(ref or "")
    action_s = str(action or "click")
    if not ref_s.startswith("@e") and action_s.startswith("@e") and ref_s in KNOWN_ACTIONS:
        ref_s, action_s = action_s, ref_s
    return ref_s, action_s, value if value is not None else positional_value


def _wait_selector(target: str, refs: list[dict[str, Any]]) -> str:
    """Resolve a --wait target to a CSS selector. @eN -> that ref's cssSelector
    (if known) else its index; otherwise treat the string as a raw selector."""
    t = str(target).strip()
    if t.startswith("@e"):
        try:
            idx = int(t.lstrip("@e")) - 1
        except ValueError:
            return t
        if 0 <= idx < len(refs) and isinstance(refs[idx], dict):
            css = refs[idx].get("cssSelector")
            if css:
                return str(css)
    return t


def _key_descriptor(key: str) -> dict[str, Any]:
    """Map a friendly key name to the fields CDP `Input.dispatchKeyEvent` wants.

    Returning {key, code, windowsVirtualKeyCode, text} lets the browser's input
    pipeline treat the keystroke as a real one (isTrusted=true), which is what
    triggers default actions like form submit on Enter -- something the JS
    `dispatchEvent(KeyboardEvent)` shim never could do."""
    k = (key or "Enter").strip()
    table = {
        "Enter": {"key": "Enter", "code": "Enter", "vk": 13, "text": "\r"},
        "Return": {"key": "Enter", "code": "Enter", "vk": 13, "text": "\r"},
        "Tab": {"key": "Tab", "code": "Tab", "vk": 9, "text": "\t"},
        "Escape": {"key": "Escape", "code": "Escape", "vk": 27, "text": ""},
        "Esc": {"key": "Escape", "code": "Escape", "vk": 27, "text": ""},
        "Backspace": {"key": "Backspace", "code": "Backspace", "vk": 8, "text": ""},
        "Space": {"key": " ", "code": "Space", "vk": 32, "text": " "},
        "ArrowDown": {"key": "ArrowDown", "code": "ArrowDown", "vk": 40, "text": ""},
        "ArrowUp": {"key": "ArrowUp", "code": "ArrowUp", "vk": 38, "text": ""},
        "ArrowLeft": {"key": "ArrowLeft", "code": "ArrowLeft", "vk": 37, "text": ""},
        "ArrowRight":{"key": "ArrowRight", "code": "ArrowRight","vk": 39, "text": ""},
    }
    spec = table.get(k)
    if spec:
        return {"key": spec["key"], "code": spec["code"], "windowsVirtualKeyCode": spec["vk"], "text": spec["text"]}
    if len(k) == 1:
        return {"key": k, "code": f"Key{k.upper()}" if k.isalpha() else k, "windowsVirtualKeyCode": ord(k.upper()), "text": k}
    return {"key": k, "code": k, "windowsVirtualKeyCode": 0, "text": ""}


def _press_via_cdp(port: int, target_id: str, css: str, idx: int, key: str) -> dict[str, Any]:
    """Real keystroke via CDP `Input.dispatchKeyEvent` so default actions fire.

    Steps: scroll element into view + focus it (page eval), then dispatch
    rawKeyDown, char (when there's text), keyUp on the page target. Falls
    back ok=false honestly if either step fails -- never fakes success."""
    focus_script = f"""
(() => {{
  const css = {json.dumps(css)};
  const idx = {int(idx)};
  let e = null;
  if (css) {{ try {{ e = document.querySelector(css); }} catch (err) {{ e = null; }} }}
  if (!css) {{
    const sel = {json.dumps(_INTERACTIVE_SEL)};
    const visible = (x) => {{ const s = getComputedStyle(x), r = x.getBoundingClientRect();
      return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity) > 0 && r.width > 0 && r.height > 0; }};
    const nodes = Array.from(document.querySelectorAll(sel)).filter(visible).slice(0, 200);
    e = nodes[idx] || null;
  }}
  if (!e) return {{ok: false, error: 'element_gone'}};
  e.scrollIntoView({{block: 'center'}});
  e.focus();
  if (document.activeElement !== e) return {{ok:false, error:'focus_failed'}};
  return {{ok: true, tag: e.tagName.toLowerCase()}};
}})()
"""
    focus = cdp.eval_tab(port, target_id, focus_script, timeout=5)
    focus_value = (focus.get("response", {}).get("result", {}).get("result", {}).get("value")) if focus.get("ok") else None
    if not isinstance(focus_value, dict) or not focus_value.get("ok"):
        return {"ok": False, "error": (focus_value or {}).get("error") or "focus_failed"}

    spec = _key_descriptor(key)
    rk = cdp.tab_cdp_call(port, target_id, "Input.dispatchKeyEvent", {"type": "rawKeyDown", **spec}, timeout=5)
    if not rk.get("ok"):
        return {"ok": False, "error": "rawKeyDown failed", "detail": rk}
    if spec.get("text"):
        cdp.tab_cdp_call(port, target_id, "Input.dispatchKeyEvent",
                         {"type": "char", "key": spec["key"], "code": spec["code"],
                          "windowsVirtualKeyCode": spec["windowsVirtualKeyCode"], "text": spec["text"]},
                         timeout=5)
    ku = cdp.tab_cdp_call(port, target_id, "Input.dispatchKeyEvent", {"type": "keyUp", **spec}, timeout=5)
    if not ku.get("ok"):
        return {"ok": False, "error": "keyUp failed", "detail": ku}
    return {"ok": True, "action": "press", "key": spec["key"], "tag": focus_value.get("tag")}


def _dispatch_action(
    port: int,
    target_id: str,
    ref_obj: dict[str, Any],
    action: str,
    value: Any,
    refs: list[dict[str, Any]],
    *,
    frame: str | None = None,
) -> dict[str, Any]:
    """Route an action to the right executor. Rich actions (upload/select/hover/
    check) and frame-scoped actions use do_actions; the simple JS actions stay on
    _execute_do (which itself resolves by cssSelector with idx fallback)."""
    css = str(ref_obj.get("cssSelector") or "")
    ref_str = ref_obj.get("ref") or "@e?"

    if frame:
        from agent_browser.do_actions import do_in_frame

        return do_in_frame(port, target_id, frame, css, action, str(value) if value is not None else None)

    if action == "upload":
        from agent_browser.do_actions import do_upload

        return do_upload(port, target_id, css, str(value or ""))
    if action == "select":
        from agent_browser.do_actions import do_select

        return do_select(port, target_id, css, str(value or ""))
    if action == "hover":
        from agent_browser.do_actions import do_hover

        return do_hover(port, target_id, css)
    if action == "check":
        from agent_browser.do_actions import do_check

        return do_check(port, target_id, css)

    if action == "press":
        # Real CDP key dispatch (isTrusted=true) so Enter actually submits
        # forms etc. JS dispatchEvent below cannot trigger default actions.
        try:
            ref_idx = int(str(ref_str).lstrip("@e")) - 1 if ref_str else 0
        except ValueError:
            ref_idx = 0
        return _press_via_cdp(port, target_id, css, ref_idx, str(value) if value else "Enter")

    return _execute_do(port, target_id, ref_obj, action, value)


def _cmd_do_batch(args: argparse.Namespace, port: int) -> int:
    """Run multiple actions in one call: --batch '[{"ref":"@e1","action":"fill","value":"x"},{"ref":"@e2","action":"click"}]'.
    Pin the initial tab, lease and refs for the whole batch. Binding changes
    always stop execution, even for steps with continueOnError:true."""
    try:
        steps = json.loads(args.batch)
    except (json.JSONDecodeError, TypeError) as exc:
        return emit(make(False, "do", "invalid --batch JSON", data={"error": str(exc)}))
    if not isinstance(steps, list) or not steps or any(not isinstance(s, dict) for s in steps):
        return emit(make(False, "do", "--batch must be a non-empty array of objects"))

    tab_result = ensure_tab(port, target_id=args.tab) if getattr(args, "tab", None) else ensure_tab(port)
    if not tab_result["ok"]:
        return emit(make(False, "do", "no tab available", data=tab_result))

    target_id = tab_result["tab"]["id"]
    initial = None
    results = []
    all_ok = True
    for i, step in enumerate(steps):
        refs_state = read_refs(port=port)
        mismatch = _binding_error(port, tab_result, refs_state)
        if initial is not None and refs_state != initial and not mismatch:
            mismatch = "refs_changed"
        if mismatch:
            return emit(make(False, "do", mismatch,
                             data={"targetId": target_id, "steps": len(steps), "results": results},
                             failure={"stage": "binding", "step": i, "error_class": mismatch}))
        initial = refs_state
        ref = str(step.get("ref") or "")
        action = str(step.get("action") or "click")
        value = step.get("value")
        refs = refs_state.get("refs", []) if isinstance(refs_state.get("refs"), list) else []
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
        ref_obj = refs[idx] if isinstance(refs[idx], dict) else {}
        r = _dispatch_action(port, target_id, ref_obj, action, value, refs, frame=step.get("frame"))
        ok = bool(r.get("ok"))
        results.append({"step": i, "ref": ref, "action": action, "ok": ok, "result": r})
        append_event("do", {"ref": ref, "action": action, "ok": ok, "batch": True})
        if not ok:
            all_ok = False
            if not step.get("continueOnError"):
                break

    return emit(
        make(
            all_ok,
            "do",
            f"batch {sum(1 for r in results if r['ok'])}/{len(steps)} ok",
            data={"steps": len(steps), "results": results},
        ),
    )


def _parse_do_parts(do_str: str) -> tuple[str, str, Any]:
    parts = do_str.split(maxsplit=2)
    if not parts:
        return "", "", None
    if len(parts) == 1:
        return parts[0] if parts[0].startswith("@e") else "", "click", None
    first, second = parts[:2]
    ref, action = (first, second) if first.startswith("@e") else (second, first)
    if not ref.startswith("@e") or action not in KNOWN_ACTIONS:
        return "", "", None
    return ref, action, parts[2] if len(parts) == 3 else None


def _execute_do_dispatch(port: int, target_id: str, do_str: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
    """Execute a `go --do` action through the same dispatcher as `ab do`.

    This keeps trusted CDP keypresses, frame/rich-action routing and ref lookup
    behavior aligned across both public entrypoints.
    """
    ref_str, action, val = _parse_do_parts(do_str)
    if not action:
        return {"ok": False, "error": "invalid or empty action"}
    if not ref_str:
        return {"ok": False, "error": "no ref in action string"}
    try:
        idx = int(ref_str.lstrip("@e")) - 1
    except ValueError:
        return {"ok": False, "error": f"invalid ref: {ref_str}"}
    if idx < 0 or idx >= len(refs):
        return {"ok": False, "error": f"ref {ref_str} out of range (max @e{len(refs)})"}
    ref_obj = refs[idx] if isinstance(refs[idx], dict) else {}
    return _dispatch_action(port, target_id, ref_obj, action, val, refs)


def _execute_do(port: int, target_id: str, ref_obj: dict, action: str, val: Any) -> dict[str, Any]:
    # Keep user values opaque. They may contain spaces, action names or "@eN".
    ref = str(ref_obj.get("ref", ""))
    if not ref.startswith("@e") or not ref[2:].isdecimal() or int(ref[2:]) < 1:
        return {"ok": False, "error": "invalid ref"}
    idx = int(ref[2:]) - 1
    css_selector = str(ref_obj.get("cssSelector") or "")
    if action == "click":
        # Do not bypass hit testing or repeat an action after a lost reply.
        return _real_click(port, target_id, css_selector, idx)

    payload = json.dumps({"idx": idx, "action": action, "value": val, "css": css_selector})
    script = _DO_SCRIPT.replace("__SELECTOR__", json.dumps(_INTERACTIVE_SEL)).replace("__PAYLOAD__", payload)
    result = cdp.eval_tab(port, target_id, script, timeout=10)
    value_out = (
        result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    )
    if isinstance(value_out, dict):
        return value_out
    return {"ok": False, "error": "eval failed"}


def _real_click(port: int, target_id: str, css_selector: str, idx: int) -> dict[str, Any]:
    """Dispatch a real CDP mouse click at the element center.

    This preserves browser user-gesture semantics, which plain `element.click()`
    does not. OAuth popup flows and other gesture-gated actions depend on this.
    Use ordinal lookup only for snapshots without a CSS selector.
    """
    payload = json.dumps({"idx": idx, "css": css_selector})
    rect_script = """
(async (payload) => {
  const {idx, css} = payload;
  const visible = (e) => { const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&parseFloat(s.opacity)>0&&r.width>0&&r.height>0; };
  let e = null;
  if (css) { try { e = document.querySelector(css); } catch(err) { e = null; } }
  if (!css) e = Array.from(document.querySelectorAll(__SELECTOR__)).filter(visible)[idx];
  if (!e) return {ok:false, error:'element_gone'};
  if (!visible(e)) return {ok:false, error:'element_hidden'};
  e.scrollIntoView({block:'center',behavior:'instant'});
  if (e.matches(':disabled') || e.closest('[aria-disabled="true"],[inert]'))
    return {ok:false, error:'element_disabled'};
  const r = e.getBoundingClientRect();
  const x = (Math.max(0,r.left) + Math.min(innerWidth,r.right))/2;
  const y = (Math.max(0,r.top) + Math.min(innerHeight,r.bottom))/2;
  if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight)
    return {ok:false, error:'element_offscreen'};
  if (getComputedStyle(e).pointerEvents === 'none' || !e.contains(document.elementFromPoint(x,y)))
    return {ok:false, error:'element_obscured'};
  return {
    ok:true, x, y,
    tag:e.tagName.toLowerCase(),
    url:location.href
  };
})(__PAYLOAD__)
"""
    rect_result = cdp.eval_tab(
        port,
        target_id,
        rect_script.replace("__SELECTOR__", json.dumps(_INTERACTIVE_SEL)).replace("__PAYLOAD__", payload),
        timeout=10,
    )
    rect = (
        rect_result.get("response", {}).get("result", {}).get("result", {}).get("value")
        if rect_result.get("ok")
        else None
    )
    if not isinstance(rect, dict) or not rect.get("ok"):
        if isinstance(rect, dict):
            return rect
        return {"ok": False, "error": rect_result.get("error") or "click_rect_eval_failed"}

    x = float(rect["x"])
    y = float(rect["y"])
    from agent_browser.bridge import chrome_is_user_visible

    if chrome_is_user_visible():
        front = cdp.tab_cdp_call(
            port,
            target_id,
            "Page.bringToFront",
            {},
            timeout=8.0,
        )
        if not front.get("ok"):
            return {"ok": False, "error": front.get("error", "bring_to_front_failed")}
    moved = cdp.tab_cdp_call(
        port,
        target_id,
        "Input.dispatchMouseEvent",
        {"type": "mouseMoved", "x": x, "y": y},
        timeout=8.0,
    )
    if not moved.get("ok"):
        return {"ok": False, "error": moved.get("error", "mouse_move_failed")}
    pressed = cdp.tab_cdp_call(
        port,
        target_id,
        "Input.dispatchMouseEvent",
        {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
        timeout=8.0,
    )
    if not pressed.get("ok"):
        return {"ok": False, "dispatchAttempted": True, "error": pressed.get("error", "mouse_press_failed")}
    released = cdp.tab_cdp_call(
        port,
        target_id,
        "Input.dispatchMouseEvent",
        {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
        timeout=8.0,
    )
    if not released.get("ok"):
        return {"ok": False, "dispatchAttempted": True, "error": released.get("error", "mouse_release_failed")}
    return {
        "ok": True,
        "action": "click",
        "tag": rect.get("tag"),
        "url": rect.get("url"),
        "x": round(x),
        "y": round(y),
        "dispatch": "cdp_mouse",
    }


# Interactive selector kept in sync with simphtml_inject.js collectRefs so the
# idx fallback reproduces the same ref ordering `look` emitted.
_INTERACTIVE_SEL = "a[href],button,input,textarea,select,[role=button],[role=link],[role=menuitem],[role=tab],[role=checkbox],[role=radio],[onclick],[tabindex]"

_DO_SCRIPT = """
(async (payload) => {
  const {idx, action, value, css} = payload;
  const visible = (e) => { const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&parseFloat(s.opacity)>0&&r.width>0&&r.height>0; };
  let e = null;
  if (css) { try { e = document.querySelector(css); } catch(err) { e = null; } }
  if (!css) e = Array.from(document.querySelectorAll(__SELECTOR__)).filter(visible)[idx];
  if (!e) return {ok:false, error:'element_gone'};
  if (!visible(e)) return {ok:false, error:'element_hidden'};
  e.scrollIntoView({block:'center',behavior:'instant'});
  if (action === 'fill' || action === 'type') { e.focus(); e.value = value || ''; e.dispatchEvent(new Event('input',{bubbles:true})); e.dispatchEvent(new Event('change',{bubbles:true})); return {ok:true, action, tag:e.tagName.toLowerCase()}; }
  if (action === 'press') { e.focus(); e.dispatchEvent(new KeyboardEvent('keydown',{key:value||'Enter',bubbles:true})); e.dispatchEvent(new KeyboardEvent('keyup',{key:value||'Enter',bubbles:true})); return {ok:true, action, key:value||'Enter'}; }
  if (action === 'get') return {ok:true, action, text:(e.innerText||e.value||'').trim().slice(0,500), href:e.href||null, tag:e.tagName.toLowerCase()};
  if (action === 'scroll') { e.scrollIntoView({block:'center',behavior:'smooth'}); return {ok:true, action, tag:e.tagName.toLowerCase()}; }
  return {ok:false, error:'unsupported action: '+action};
})(__PAYLOAD__)
"""


def _cmd_do_label(args: argparse.Namespace, label: str, ref: str, action: str, value: Any) -> int:
    from agent_browser.label_route import label_eval

    _LABEL_ACTIONS = ("click", "fill", "type", "press", "get", "scroll")

    if not ref:
        return emit(make(False, "do", "ref required"))

    if ref.startswith("@e"):
        return emit(make(False, "do", "@eN refs not supported in label mode"))

    if action not in _LABEL_ACTIONS:
        return emit(make(False, "do", f"unsupported action: {action}"))

    js = _label_action_js(ref, action, value)
    result = label_eval(label, js, timeout=15.0, prefer_tab=getattr(args, "tab", None), follow_active=bool(getattr(args, "active", False)))
    if not result.get("ok"):
        return emit(make(False, "do", "failed", data=result))

    try:
        data = json.loads(result["result"]) if isinstance(result.get("result"), str) else result.get("result", {})
    except Exception:
        data = {"raw": result.get("result")}

    ok = data.get("ok", False) if isinstance(data, dict) else True
    return emit(make(ok, "do", "done" if ok else "failed", data=data))


def _label_action_js(selector: str, action: str, value: Any) -> str:
    val_js = json.dumps(value or "")
    sel_js = json.dumps(selector)
    return (
        f"(function(){{ var e=document.querySelector({sel_js});"
        f"if(!e) return JSON.stringify({{ok:false,error:'not found: '+{sel_js}}});"
        f"e.scrollIntoView({{block:'center'}});"
        f"if('{action}'==='click'){{e.click();return JSON.stringify({{ok:true,action:'{action}',url:location.href}});}}"
        f"if('{action}'==='fill'||'{action}'==='type'){{e.focus();e.value={val_js};e.dispatchEvent(new Event('input',{{bubbles:true}}));e.dispatchEvent(new Event('change',{{bubbles:true}}));return JSON.stringify({{ok:true,action:'{action}'}});}}"
        f"if('{action}'==='press'){{e.focus();e.dispatchEvent(new KeyboardEvent('keydown',{{key:{val_js},bubbles:true}}));e.dispatchEvent(new KeyboardEvent('keyup',{{key:{val_js},bubbles:true}}));return JSON.stringify({{ok:true,action:'{action}'}});}}"
        f"if('{action}'==='get')return JSON.stringify({{ok:true,text:(e.innerText||e.value||'').slice(0,500)}});"
        f"if('{action}'==='scroll'){{e.scrollIntoView({{block:'center',behavior:'smooth'}});return JSON.stringify({{ok:true,action:'scroll'}});}}"
        f"return JSON.stringify({{ok:false,error:'unsupported: {action}'}});}})()"
    )
