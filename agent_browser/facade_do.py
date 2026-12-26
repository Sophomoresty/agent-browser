"""Facade `do` command: run a single ref action or a JSON batch on the sticky tab."""

from __future__ import annotations

import argparse
import json
from typing import Any

from agent_browser import cdp
from agent_browser.auto_recover import ensure_tab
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


def _ref(state: dict, name: str) -> dict | None:
    if not name.startswith("@e") or not name[2:].isdecimal() or not isinstance(state.get("refs"), list):
        return None
    item = next((r for r in state.get("refs", []) if isinstance(r, dict) and r.get("ref") == name), None)
    if item is None or not state.get("snapshotId"):
        return None
    return {"ref": name, "token": state["snapshotId"]}


def _failure(target: str, error: str, port: int, **details: Any) -> dict:
    failure = {"stage": "do", "error_class": error, **details}
    if error in ("stale_ref", "ref_not_found"):
        failure["recovery"] = {"command": f"br look --tab {target} --port {port}"}
    return failure


def _invalid_action(action: str, value: Any) -> str:
    if action not in KNOWN_ACTIONS:
        return "unknown_action"
    if isinstance(value, (list, dict)):
        return "invalid_value"
    if action in ("fill", "type", "upload", "select") and value is None:
        return "missing_value"
    return ""


def cmd_do(args: argparse.Namespace) -> int:
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("do", route, args)
    port, label = route["port"], route.get("live_label")
    if getattr(args, "batch", None) is not None:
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

    invalid = _invalid_action(action, value)
    if invalid:
        return emit(make(False, "do", invalid, failure={"stage": "validation", "error_class": invalid}))
    if label:
        if getattr(args, "wait", None) or getattr(args, "frame", None):
            return emit(
                make(
                    False,
                    "do",
                    "live actions require a separate wait and do not support --frame",
                    failure={"stage": "validation", "error_class": "unsupported_live_option"},
                )
            )
        return _cmd_do_label(args, label, ref, action, value)

    tab_result = ensure_tab(port, target_id=args.tab) if getattr(args, "tab", None) else ensure_tab(port)
    if not tab_result["ok"]:
        return emit(make(False, "do", "no tab available", data=tab_result))

    target_id = tab_result["tab"]["id"]
    refs_state = read_refs(port=port)
    mismatch = _binding_error(port, tab_result, refs_state)
    if mismatch:
        return emit(
            make(
                False,
                "do",
                mismatch,
                data={"targetId": target_id},
                failure={"stage": "binding", "error_class": mismatch},
            )
        )
    frame = getattr(args, "frame", None)

    if not ref:
        return emit(make(False, "do", "ref required"))

    # --frame mode: in-frame elements have no @eN refs (simphtml doesn't pierce
    # iframes), so the positional `ref` is a raw CSS selector resolved inside the
    # frame. Skip the top-level ref lookup entirely.
    if frame:
        result = _dispatch_action(port, target_id, {"cssSelector": ref, "ref": ref}, action, value, frame=frame)
        append_event("do", {"ref": ref, "action": action, "frame": frame, "ok": result.get("ok")})
        return emit(
            make(
                result.get("ok", False),
                "do",
                "action done" if result.get("ok") else "action failed",
                data={"ref": ref, "action": action, "frame": frame, "result": result},
            ),
        )

    ref_obj = _ref(refs_state, ref)
    if not ref_obj:
        return emit(
            make(
                False,
                "do",
                "ref not found",
                data={"ref": ref, "available": len(refs_state.get("refs", []))},
                failure=_failure(target_id, "ref_not_found", port),
            )
        )

    wait_target = getattr(args, "wait", None)
    wait_binding = _ref(refs_state, wait_target) if wait_target and wait_target.startswith("@") else None
    if wait_target and wait_target.startswith("@") and not wait_binding:
        return emit(make(False, "do", "wait ref not found", failure=_failure(target_id, "ref_not_found", port)))

    requested = getattr(args, "monitor", True)
    monitor_on = False
    if requested:
        from agent_browser.monitor import start_monitor

        monitor_on = start_monitor(port, target_id)

    result = _dispatch_action(port, target_id, ref_obj, action, value)

    # --wait "@eM" or "selector": after the action, wait for the target to appear.
    wait_info = None
    if wait_target and result.get("ok"):
        from agent_browser.do_actions import wait_for_ref

        satisfied = wait_for_ref(port, target_id, wait_binding or wait_target, timeout=10.0)
        wait_info = {"target": wait_target, "satisfied": satisfied}
        if not wait_binding:
            wait_info["selector"] = wait_target
    timed_out = wait_info is not None and not wait_info["satisfied"]

    monitor_changes = None
    if monitor_on:
        from agent_browser.monitor import diff_monitor

        report = diff_monitor(port, target_id)
        if report.get("ok"):
            monitor_changes = report

    changes = {}
    if monitor_changes is not None:
        counts = monitor_changes.get("counts") or {}
        changes = {
            "element_delta": int(counts.get("added") or 0) - int(counts.get("removed") or 0),
            "transient_count": int(counts.get("transients") or 0),
        }

    ok = bool(result.get("ok")) and not timed_out
    append_event("do", {"ref": ref, "action": action, "ok": ok})

    return emit(
        make(
            ok,
            "do",
            "action completed but wait timed out" if timed_out else "action done" if ok else "action failed",
            failure=(
                {"stage": "wait", "error_class": "wait_timeout"}
                if timed_out
                else _failure(target_id, result.get("error") or "action_failed", port)
                if not ok
                else None
            ),
            data={
                "ref": ref,
                "action": action,
                "result": result,
                **({"changes": changes} if changes else {}),
                **({"monitorUnavailable": True} if requested and monitor_changes is None else {}),
                **({"monitorChanges": monitor_changes} if monitor_changes is not None else {}),
                **({"wait": wait_info} if wait_info is not None else {}),
            },
        ),
    )


def _normalize_ref_action(
    ref: Any, action: Any, *, value: Any = None, positional_value: Any = None
) -> tuple[str, str, Any]:
    """Normalize CLI action order and optional third positional value.

    Accept both `do @e1 press Enter` and `do press @e1 Enter`, while keeping
    `--value` authoritative when both forms are supplied.
    """
    ref_s = str(ref or "")
    action_s = str(action or "click")
    if not ref_s.startswith("@e") and action_s.startswith("@e") and ref_s in KNOWN_ACTIONS:
        ref_s, action_s = action_s, ref_s
    return ref_s, action_s, value if value is not None else positional_value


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
        "ArrowRight": {"key": "ArrowRight", "code": "ArrowRight", "vk": 39, "text": ""},
    }
    spec = table.get(k)
    if spec:
        return {"key": spec["key"], "code": spec["code"], "windowsVirtualKeyCode": spec["vk"], "text": spec["text"]}
    if len(k) == 1:
        return {
            "key": k,
            "code": f"Key{k.upper()}" if k.isalpha() else k,
            "windowsVirtualKeyCode": ord(k.upper()),
            "text": k,
        }
    return {"key": k, "code": k, "windowsVirtualKeyCode": 0, "text": ""}


def _press_via_cdp(port: int, target_id: str, binding: dict, key: str) -> dict[str, Any]:
    """Real keystroke via CDP `Input.dispatchKeyEvent` so default actions fire.

    Steps: scroll element into view + focus it (page eval), then dispatch
    rawKeyDown, char (when there's text), keyUp on the page target. Falls
    back ok=false honestly if either step fails -- never fakes success."""
    focus_script = f"""
(() => {{
  const e = window.__ab_simphtml?.resolve?.({json.dumps(binding)});
  if (!e) return {{ok:false, error:'stale_ref'}};
  if (e.matches(':disabled') || e.closest('[aria-disabled="true"],[inert]'))
    return {{ok:false, error:'element_disabled'}};
  e.scrollIntoView({{block: 'center'}});
  e.focus();
  if (e !== window.__ab_simphtml?.resolve?.({json.dumps(binding)})) return {{ok:false, error:'stale_ref'}};
  if (document.activeElement !== e) return {{ok:false, error:'focus_failed'}};
  return {{ok: true, tag: e.tagName.toLowerCase()}};
}})()
"""
    spec = _key_descriptor(key)
    events = [{"type": "rawKeyDown", **spec}]
    if spec.get("text"):
        events.append({"type": "char", **spec})
    events.append({"type": "keyUp", **spec})
    dispatched = cdp.dispatch_input(port, target_id, focus_script, "Input.dispatchKeyEvent", lambda _: events)
    if not dispatched["ok"]:
        return dispatched
    return {"ok": True, "action": "press", "key": spec["key"], "tag": dispatched.get("tag")}


def _dispatch_action(
    port: int,
    target_id: str,
    ref_obj: dict[str, Any],
    action: str,
    value: Any,
    *,
    frame: str | None = None,
) -> dict[str, Any]:
    """Resolve managed references within each action, including rich controls."""
    if frame:
        from agent_browser.do_actions import do_in_frame

        return do_in_frame(
            port, target_id, frame, ref_obj["cssSelector"], action, str(value) if value is not None else None
        )

    from agent_browser import do_actions

    if action == "upload":
        return do_actions.do_upload(port, target_id, ref_obj, str(value or ""))
    if action == "select":
        return do_actions.do_select(port, target_id, ref_obj, str(value))
    if action == "hover":
        return do_actions.do_hover(port, target_id, ref_obj)
    if action == "check":
        return do_actions.do_check(port, target_id, ref_obj)
    if action == "press":
        return _press_via_cdp(port, target_id, ref_obj, str(value or "Enter"))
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
    failure = None
    all_ok = True
    for i, step in enumerate(steps):
        refs_state = read_refs(port=port)
        mismatch = _binding_error(port, tab_result, refs_state)
        if initial is not None and refs_state != initial and not mismatch:
            mismatch = "refs_changed"
        if mismatch:
            return emit(
                make(
                    False,
                    "do",
                    mismatch,
                    data={"targetId": target_id, "steps": len(steps), "results": results},
                    failure={"stage": "binding", "step": i, "error_class": mismatch},
                )
            )
        if initial is None:
            initial = refs_state
            for j, entry in enumerate(steps):
                name, op = str(entry.get("ref") or ""), str(entry.get("action", "click"))
                error = _invalid_action(op, entry.get("value"))
                if (
                    set(entry) - {"ref", "action", "value", "continueOnError", "frame"}
                    or not isinstance(entry.get("continueOnError", False), bool)
                    or "frame" in entry
                    and (
                        not isinstance(entry["frame"], str)
                        or not entry["frame"].strip()
                        or not name.strip()
                        or name.startswith("@")
                    )
                ):
                    error = "invalid_step"
                if entry.get("frame"):
                    from agent_browser.do_actions import _FRAME_ACTION_BODY

                    if op not in _FRAME_ACTION_BODY or not isinstance(entry.get("ref"), str):
                        error = "invalid_frame_step"
                elif not _ref(initial, name):
                    error = "ref_not_found"
                if error:
                    return emit(
                        make(
                            False,
                            "do",
                            error.replace("_", " "),
                            failure=_failure(target_id, error, port, step=j, stage="validation"),
                            data={"steps": len(steps), "results": []},
                        )
                    )

        ref, action = str(step["ref"]), step.get("action", "click")
        frame = step.get("frame")
        ref_obj = {"cssSelector": ref} if frame else _ref(initial, ref)
        assert ref_obj
        r = _dispatch_action(port, target_id, ref_obj, action, step.get("value"), frame=frame)
        ok = bool(r.get("ok"))
        results.append({"step": i, "ref": ref, "action": action, "ok": ok, "result": r})
        append_event("do", {"ref": ref, "action": action, "ok": ok, "batch": True})
        if not ok:
            all_ok = False
            error = r.get("error") or "action_failed"
            failure = _failure(target_id, error, port, step=i)
            if not step.get("continueOnError") or error == "stale_ref" or r.get("dispatchAttempted"):
                break

    return emit(
        make(
            all_ok,
            "do",
            f"batch {sum(1 for r in results if r['ok'])}/{len(steps)} ok",
            data={"steps": len(steps), "results": results},
            failure=failure,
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


def _execute_do_dispatch(port: int, target_id: str, do_str: str, state: dict) -> dict[str, Any]:
    ref, action, value = _parse_do_parts(do_str)
    invalid = _invalid_action(action, value)
    if invalid:
        return {"ok": False, "error": invalid}
    binding = _ref(state, ref)
    if not binding:
        return {"ok": False, "error": "ref_not_found"}
    return _dispatch_action(port, target_id, binding, action, value)


def _execute_do(port: int, target_id: str, ref_obj: dict, action: str, val: Any) -> dict[str, Any]:
    if action == "click":
        return _real_click(port, target_id, ref_obj)

    payload = json.dumps({**ref_obj, "action": action, "value": val})
    script = _DO_SCRIPT.replace("__PAYLOAD__", payload)
    result = cdp.eval_tab(port, target_id, script, timeout=10)
    value_out = (
        result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    )
    if isinstance(value_out, dict):
        return value_out
    return {"ok": False, "error": "eval failed"}


def _real_click(port: int, target_id: str, binding: dict) -> dict[str, Any]:
    """Dispatch a real CDP mouse click at the element center.

    This preserves browser user-gesture semantics, which plain `element.click()`
    does not. OAuth popup flows and other gesture-gated actions depend on this.
    """
    payload = json.dumps(binding)
    rect_script = """
(async (payload) => {
  // Let Chrome commit the focus/viewport update before hit testing. Background
  // tabs may pause animation frames, so bound the wait with a timer.
  await new Promise(resolve => {
    const timer = setTimeout(resolve, 120);
    requestAnimationFrame(() => { clearTimeout(timer); resolve(); });
  });
  const e = window.__ab_simphtml?.resolve?.(payload);
  if (!e) return {ok:false, error:'stale_ref'};
  const visible = (e) => { const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&parseFloat(s.opacity)>0&&r.width>0&&r.height>0; };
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

    def events(rect):
        x, y = rect["x"], rect["y"]
        press = {"x": x, "y": y, "button": "left", "clickCount": 1}
        return [
            {"type": "mouseMoved", "x": x, "y": y},
            {"type": "mousePressed", **press},
            {"type": "mouseReleased", **press},
        ]

    script = rect_script.replace("__PAYLOAD__", payload)
    rect = cdp.dispatch_input(port, target_id, script, "Input.dispatchMouseEvent", events)
    if not rect.get("ok"):
        return rect
    return {
        "ok": True,
        "action": "click",
        "tag": rect.get("tag"),
        "url": rect.get("url"),
        "x": round(rect["x"]),
        "y": round(rect["y"]),
        "dispatch": "cdp_mouse",
    }


_DO_SCRIPT = """
((payload) => {
  const {action, value} = payload;
  const e = window.__ab_simphtml?.resolve?.(payload);
  if (!e) return {ok:false, error:'stale_ref'};
  const visible = (e) => { const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&parseFloat(s.opacity)>0&&r.width>0&&r.height>0; };
  if (!visible(e)) return {ok:false, error:'element_hidden'};
  e.scrollIntoView({block:'center',behavior:'instant'});
  if (action === 'fill' || action === 'type') {
    if (e.matches(':disabled') || e.readOnly || e.closest('[aria-disabled="true"],[inert]')) return {ok:false,error:'element_disabled'};
    if (!e.matches('input,textarea') && !e.isContentEditable) return {ok:false,error:'not_editable'};
    if (e.matches('input[type=file],input[type=checkbox],input[type=radio],input[type=button],input[type=submit]'))
      return {ok:false,error:'not_editable'};
    e.focus();
    if (e !== window.__ab_simphtml?.resolve?.(payload)) return {ok:false,error:'stale_ref'};
    const text = String(value ?? '');
    if (e.isContentEditable) e.textContent = text;
    else {
      // Invoke the platform setter even on controlled framework inputs.
      const proto = e instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, text);
      if (e.value !== text) return {ok:false,error:'value_rejected'};
    }
    e.dispatchEvent(new Event('input',{bubbles:true}));
    e.dispatchEvent(new Event('change',{bubbles:true}));
    return {ok:true, action, tag:e.tagName.toLowerCase()};
  }
  if (action === 'get') {
    if (e.matches('input[type=password],input[type=hidden]')) return {ok:false,error:'sensitive_value'};
    return {ok:true,action,text:(e.innerText||e.value||'').trim().slice(0,500),href:e.href||null,tag:e.tagName.toLowerCase()};
  }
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
    result = label_eval(
        label,
        js,
        timeout=15.0,
        prefer_tab=getattr(args, "tab", None),
        follow_active=bool(getattr(args, "active", False)),
    )
    if not result.get("ok"):
        return emit(make(False, "do", "failed", data=result))

    try:
        data = json.loads(result["result"]) if isinstance(result.get("result"), str) else result.get("result", {})
    except Exception:
        data = {"raw": result.get("result")}

    ok = bool(data.get("ok")) if isinstance(data, dict) else False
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
