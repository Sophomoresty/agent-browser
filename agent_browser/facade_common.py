"""Shared facade helpers: wait execution, network-idle probe, and the `wait` command."""

from __future__ import annotations

import argparse
import json
import time

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, format_wait_result, is_human_mode
from agent_browser.auto_recover import ensure_tab
from agent_browser.config import CHROME_PORT, FACADE_PORT
from agent_browser.envelope import emit, make

LIVE_LABELS = frozenset({"son", "union"})


def emit_route_failure(phase: str, route: dict, args: argparse.Namespace) -> int:
    summary = str(route.get("summary") or "label route failed")
    if is_human_mode(args):
        return emit_agent_error(summary)
    return emit(
        make(
            False,
            phase,
            summary,
            data=route,
            failure={
                "error_class": route.get("error_class") or "unknown_label",
                "symptoms": [summary],
                "recovery": {"command": route.get("recovery")} if route.get("recovery") else None,
            },
        ),
        compact=True,
    )


def resolve_command_port(args: argparse.Namespace) -> dict:
    """Route a facade command to a CDP port or a live-bridge label.

    Instance names never fall through to live-bridge. Only son/union do.
    """
    port = getattr(args, "port", None) or FACADE_PORT
    label = getattr(args, "label", None)
    if not label:
        return {"ok": True, "port": int(port), "live_label": None}
    if label == "managed":
        return {"ok": True, "port": int(CHROME_PORT), "live_label": None}

    from agent_browser.instances import load_instances, running_port_for_label

    registered = load_instances()
    if label in registered:
        inst_port = running_port_for_label(label)
        if inst_port:
            return {"ok": True, "port": inst_port, "live_label": None}
        return {
            "ok": False,
            "error_class": "instance_not_running",
            "summary": f"instance '{label}' is not running",
            "recovery": f"agent-browser-cli instance-up --name {label} ",
            "label": label,
        }
    if label in LIVE_LABELS:
        return {"ok": True, "port": int(port), "live_label": label}
    available = sorted({*registered.keys(), "managed"})
    return {
        "ok": False,
        "error_class": "unknown_label",
        "summary": f"unknown label '{label}'",
        "recovery": "agent-browser-cli instance-list ",
        "label": label,
        "available": available,
    }


def reject_live_label(phase: str, args: argparse.Namespace) -> int:
    summary = f"{phase} is CDP-only; son/union live labels are unsupported"
    if is_human_mode(args):
        return emit_agent_error(summary)
    return emit(make(False, phase, f"{phase} is CDP-only"), compact=True)


def cmd_wait(args: argparse.Namespace) -> int:
    route = resolve_command_port(args)
    if not route.get("ok"):
        return emit_route_failure("wait", route, args)
    if route.get("live_label"):
        return reject_live_label("wait", args)
    port = route["port"]
    condition = getattr(args, "condition", "") or "load"
    value = getattr(args, "value", None)
    timeout = float(getattr(args, "timeout", 15.0) or 15.0)

    tab_result = ensure_tab(port)
    if not tab_result["ok"]:
        if is_human_mode(args):
            return emit_agent_error("no page open")
        return emit(make(False, "wait", "no tab available"), compact=True)

    tab = tab_result["tab"]
    satisfied = _execute_wait(port, tab["id"], f"{condition}:{value}" if value else condition, timeout=timeout)

    if is_human_mode(args):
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
