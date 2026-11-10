"""Facade `do` command: run a single ref action or a JSON batch on the sticky tab."""

from __future__ import annotations

import argparse
import json
from typing import Any

from agent_browser import cdp
from agent_browser.agent_output import (
    emit_agent,
    emit_agent_error,
    format_action_result,
    format_changes,
    is_human_mode,
)
from agent_browser.auto_recover import ensure_tab
from agent_browser.commands.page import dom_signature, page_snapshot
from agent_browser.envelope import emit, make
from agent_browser.state import append_event, read_refs

KNOWN_ACTIONS = ("click", "fill", "type", "press", "scroll", "get", "select", "hover", "check", "upload")


def cmd_do(args: argparse.Namespace) -> int:
    from agent_browser.facade_common import emit_route_failure, resolve_command_port

    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("do", route, args)
    port, label = route["port"], route.get("live_label")
    if getattr(args, "batch", None):
        if label:
            if is_human_mode(args):
                return emit_agent_error("--batch not supported with --label")
            return emit(make(False, "do", "--batch not supported with --label"), compact=True)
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

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_human_mode(args):
            return emit_agent_error("no page open. Use: ab go <url>")
        return emit(make(False, "do", "no tab available", data=tab_result), compact=True)

    tab = tab_result["tab"]
    refs_state = read_refs(port=port)
    refs = refs_state.get("refs", []) if isinstance(refs_state.get("refs"), list) else []
    target_id = refs_state.get("targetId") or tab["id"]
    frame = getattr(args, "frame", None)

    if not ref:
        if is_human_mode(args):
            return emit_agent_error("missing ref. Use: ab do @e1 click")
        return emit(make(False, "do", "ref required"), compact=True)

    # --frame mode: in-frame elements have no @eN refs (simphtml doesn't pierce
    # iframes), so the positional `ref` is a raw CSS selector resolved inside the
    # frame. Skip the top-level ref lookup entirely.
    if frame:
        result = _dispatch_action(port, target_id, {"cssSelector": ref, "ref": ref}, action, value, refs, frame=frame)
        append_event("do", {"ref": ref, "action": action, "frame": frame, "ok": result.get("ok")})
        if is_human_mode(args):
            return emit_agent(format_action_result(result, ref=ref, action=action))
        return emit(
            make(
                result.get("ok", False),
                "do",
                "action done" if result.get("ok") else "action failed",
                data={"ref": ref, "action": action, "frame": frame, "result": result},
            ),
            compact=True,
        )

    try:
        idx = int(str(ref).lstrip("@e")) - 1
    except ValueError:
        if is_human_mode(args):
            return emit_agent_error(f"invalid ref: {ref}. Format: @e1, @e2, ...")
        return emit(make(False, "do", f"invalid ref: {ref}"), compact=True)

    if idx < 0 or idx >= len(refs):
        if is_human_mode(args):
            return emit_agent_error(f"ref {ref} not found ({len(refs)} available). Run: ab look")
        return emit(make(False, "do", "ref not found", data={"ref": ref, "available": len(refs)}), compact=True)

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
        if not satisfied:
            result = {**result, "ok": False, "error": f"wait target not found: {wait_target}", "wait": wait_info}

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

    append_event("do", {"ref": ref, "action": action, "ok": result.get("ok")})

    if is_human_mode(args):
        line = format_action_result(result, ref=ref, action=action)
        if wait_info is not None:
            line += f"\nwait {wait_info['target']}: {'satisfied' if wait_info['satisfied'] else 'TIMEOUT'}"
        if monitor_changes is not None:
            # Monitor diff is the authoritative change line; the coarse signature
            # delta is suppressed to avoid a second, less precise summary.
            from agent_browser.monitor import format_changes_report

            mline = format_changes_report(monitor_changes)
            if mline:
                line += f"\n{mline}"
            return emit_agent(line)
        change_line = format_changes(changes)
        return emit_agent(f"{line}\n{change_line}" if change_line else line)
    return emit(
        make(
            result.get("ok", False),
            "do",
            "action done" if result.get("ok") else "action failed",
            data={
                "ref": ref,
                "action": action,
                "result": result,
                "changes": changes,
                "monitorChanges": monitor_changes,
                "wait": wait_info,
            },
        ),
        compact=True,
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
  if (!e) {{
    const sel = {json.dumps(_INTERACTIVE_SEL)};
    const visible = (x) => {{ const s = getComputedStyle(x), r = x.getBoundingClientRect();
      return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity) > 0 && r.width > 0 && r.height > 0; }};
    const nodes = Array.from(document.querySelectorAll(sel)).filter(visible).slice(0, 200);
    e = nodes[idx] || null;
  }}
  if (!e) return {{ok: false, error: 'element_gone'}};
  e.scrollIntoView({{block: 'center'}});
  e.focus();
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

    do_str = f"{action} {ref_str}" + (f" {value}" if value else "")
    return _execute_do(port, target_id, do_str, refs)


def _cmd_do_batch(args: argparse.Namespace, port: int) -> int:
    """Run multiple actions in one call: --batch '[{"ref":"@e1","action":"fill","value":"x"},{"ref":"@e2","action":"click"}]'.
    Steps run sequentially on the sticky tab; refs are re-read before each step so a
    DOM change from an earlier step is reflected. Stops at the first failed step
    unless the step has continueOnError:true."""
    try:
        steps = json.loads(args.batch)
    except (json.JSONDecodeError, TypeError) as exc:
        if is_human_mode(args):
            return emit_agent_error(f"invalid --batch JSON: {exc}")
        return emit(make(False, "do", "invalid --batch JSON", data={"error": str(exc)}), compact=True)
    if not isinstance(steps, list) or not steps:
        if is_human_mode(args):
            return emit_agent_error("--batch must be a non-empty JSON array of steps")
        return emit(make(False, "do", "--batch must be a non-empty array"), compact=True)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_human_mode(args):
            return emit_agent_error("no page open. Use: ab go <url>")
        return emit(make(False, "do", "no tab available", data=tab_result), compact=True)

    results = []
    all_ok = True
    for i, step in enumerate(steps):
        ref = str(step.get("ref") or "")
        action = str(step.get("action") or "click")
        value = step.get("value")
        refs_state = read_refs(port=port)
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
        ref_obj = refs[idx] if isinstance(refs[idx], dict) else {}
        r = _dispatch_action(port, target_id, ref_obj, action, value, refs, frame=step.get("frame"))
        ok = bool(r.get("ok"))
        results.append({"step": i, "ref": ref, "action": action, "ok": ok, "result": r})
        append_event("do", {"ref": ref, "action": action, "ok": ok, "batch": True})
        if not ok:
            all_ok = False
            if not step.get("continueOnError"):
                break

    if is_human_mode(args):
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


def _parse_do_parts(do_str: str) -> tuple[str, str, Any]:
    parts = do_str.strip().split()
    if not parts:
        return "", "", None
    action = parts[0] if parts[0] in KNOWN_ACTIONS else "click"
    ref_str = ""
    val = None
    for i, part in enumerate(parts):
        if part.startswith("@e"):
            ref_str = part
        elif part in KNOWN_ACTIONS:
            action = part
        elif val is None:
            if action in ("fill", "type") and ref_str:
                val = " ".join(parts[i:])
                break
            val = part
    if not ref_str:
        ref_str = parts[1] if len(parts) > 1 and parts[1].startswith("@e") else ""
    return ref_str, action, val


def _execute_do_dispatch(port: int, target_id: str, do_str: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
    """Execute a `go --do` action through the same dispatcher as `ab do`.

    This keeps trusted CDP keypresses, frame/rich-action routing and ref lookup
    behavior aligned across both public entrypoints.
    """
    ref_str, action, val = _parse_do_parts(do_str)
    if not action:
        return {"ok": False, "error": "empty action"}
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

    # Locate the element by the ref's cssSelector (from simphtml/look), falling
    # back to DOM-order idx over the same interactive selector when the ref has
    # no selector or the selector no longer matches. This keeps `do` aligned with
    # the ref numbering `look` produced instead of a fragile bare index.
    css_selector = ""
    ref_obj = refs[idx] if isinstance(refs[idx], dict) else {}
    css_selector = str(ref_obj.get("cssSelector") or "")

    if action == "click":
        real_click = _real_click(port, target_id, css_selector, idx)
        if real_click.get("ok"):
            return real_click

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
    Falls back to the same selector/index resolution model as `_DO_SCRIPT`.
    """
    payload = json.dumps({"idx": idx, "css": css_selector})
    rect_script = """
(async (payload) => {
  const {idx, css} = payload;
  const visible = (e) => { const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&parseFloat(s.opacity)>0&&r.width>0&&r.height>0; };
  let e = null;
  if (css) { try { e = document.querySelector(css); } catch(err) { e = null; } }
  if (!e || !visible(e)) {
    const nodes = Array.from(document.querySelectorAll(__SELECTOR__)).filter(visible).slice(0,200);
    e = nodes[idx] || e;
  }
  if (!e) return {ok:false, error:'element_gone'};
  e.scrollIntoView({block:'center'});
  const r = e.getBoundingClientRect();
  return {
    ok:true,
    x:r.left + r.width/2,
    y:r.top + r.height/2,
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
        return {"ok": False, "error": pressed.get("error", "mouse_press_failed")}
    released = cdp.tab_cdp_call(
        port,
        target_id,
        "Input.dispatchMouseEvent",
        {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
        timeout=8.0,
    )
    if not released.get("ok"):
        return {"ok": False, "error": released.get("error", "mouse_release_failed")}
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
  if (!e || !visible(e)) {
    const nodes = Array.from(document.querySelectorAll(__SELECTOR__)).filter(visible).slice(0,200);
    e = nodes[idx] || e;
  }
  if (!e) return {ok:false, error:'element_gone'};
  e.scrollIntoView({block:'center'});
  if (action === 'click') { e.click(); return {ok:true, action, tag:e.tagName.toLowerCase(), url:location.href}; }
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
        if is_human_mode(args):
            return emit_agent_error("missing selector. Use: ab do '#selector' click --label X")
        return emit(make(False, "do", "ref required"), compact=True)

    if ref.startswith("@e"):
        if is_human_mode(args):
            return emit_agent_error("@eN refs unavailable in --label mode. Use CSS selector instead.")
        return emit(make(False, "do", "@eN refs not supported in label mode"), compact=True)

    if action not in _LABEL_ACTIONS:
        if is_human_mode(args):
            return emit_agent_error(f"unsupported action for --label: {action}. Supported: {', '.join(_LABEL_ACTIONS)}")
        return emit(make(False, "do", f"unsupported action: {action}"), compact=True)

    js = _label_action_js(ref, action, value)
    result = label_eval(label, js, timeout=15.0, prefer_tab=getattr(args, "tab", None), follow_active=bool(getattr(args, "active", False)))
    if not result.get("ok"):
        if is_human_mode(args):
            return emit_agent_error(result.get("error", "label do failed"))
        return emit(make(False, "do", "failed", data=result), compact=True)

    try:
        data = json.loads(result["result"]) if isinstance(result.get("result"), str) else result.get("result", {})
    except Exception:
        data = {"raw": result.get("result")}

    ok = data.get("ok", False) if isinstance(data, dict) else True
    if is_human_mode(args):
        if not ok:
            return emit_agent_error(data.get("error", "action failed") if isinstance(data, dict) else "failed")
        return emit_agent(f"{action} on '{ref}' done")
    return emit(make(ok, "do", "done" if ok else "failed", data=data), compact=True)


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
