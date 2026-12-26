from __future__ import annotations

import argparse

from agent_browser import bridge, bridge_extension, browser_context, cdp, live, state_db
from agent_browser.config import CHROME_PORT
from agent_browser.envelope import emit, fail, make


def _fields(data: dict, *keys: str) -> dict:
    return {k: data[k] for k in keys if k in data and data[k] is not None}


def cmd_bridge_up(args: argparse.Namespace) -> int:
    stealth_requested = bool(getattr(args, "stealth", False))
    visible = not bool(getattr(args, "hidden", False))
    state = bridge.ensure_bridge(
        args.port,
        chrome_port=args.chrome_port,
        force_restart=bool(getattr(args, "force_restart", False)),
        visible=visible if getattr(args, "visible", False) or not visible else None,
        stealth=stealth_requested,
    )
    if state.get("error") == "browser_has_context_leases":
        return fail("bridge-up", state["error"], error_class=state["error"], recovery="br tabs")
    if args.live_port is not None:
        state["live"] = live.start_live_bridge(args.live_port)
    launch = bridge.chrome_launch_diagnostics(args.chrome_port)
    state["launchDiagnostics"] = _fields(launch, "ok", "agentReady", "port", "missingAgentFlags", "visibleMode")
    agent_ready = bool(launch.get("agentReady", launch.get("ok")))
    stealth_ready = bool(launch.get("stealthReady"))
    window = state.get("show" if visible else "hide", {})
    visibility_ok = not window or bool(window.get("ok"))
    ok = (
        bool(state.get("ok"))
        and bool(state.get("live", {}).get("ok", True))
        and agent_ready
        and (not stealth_requested or stealth_ready)
        and visibility_ok
    )
    if isinstance(state.get("stealth"), dict):
        state["stealth"]["active"] = bool(stealth_requested and stealth_ready)
    recovery = "br bridge-up --force-restart --stealth" if stealth_requested else "br bridge-up --force-restart"
    missing = (
        launch.get("missingStealthFlags")
        if stealth_requested and not stealth_ready
        else launch.get("missingAgentFlags")
    )
    error_class = (
        ("chrome_window_not_shown" if visible else "chrome_window_not_hidden")
        if not visibility_ok
        else ("stale_launch_flags" if launch.get("ok") else "bridge_not_ready")
    )
    symptoms = (
        [str(window.get("error") or "managed Chrome visibility change failed")]
        if not visibility_ok
        else (
            missing
            or [
                str(
                    state.get("error")
                    or state.get("live", {}).get("error")
                    or "managed Chrome launch diagnostics not ready"
                )
            ]
        )
    )
    failure = None if ok else {"error_class": error_class, "symptoms": symptoms, "recovery": {"command": recovery}}
    return emit(
        make(
            ok,
            "bridge-up",
            "managed Chrome bridge ready" if ok else "bridge not ready",
            data=state,
            failure=failure,
        ),
    )


def cmd_bridge_health(args: argparse.Namespace) -> int:
    info = cdp.version(args.port)
    tabs = cdp.tabs(args.port)
    chrome_info = cdp.version(CHROME_PORT)
    ext = bridge_extension.extension_status(CHROME_PORT)
    launch = bridge.chrome_launch_diagnostics(CHROME_PORT)
    owned = state_db.observed_tabs(args.port, tabs) if info else 0
    probe_ok = False
    extension_count = 0
    same_browser = False
    if info and chrome_info:
        try:
            same_browser = browser_context.endpoint(args.port) == browser_context.endpoint(CHROME_PORT)
            with browser_context.browser(args.port) as client:
                targets = client.targets()
            extension_count = sum(1 for t in targets.values() if t.get("url", "").startswith("chrome-extension://"))
            probe_ok = True
        except browser_context.ContextError:
            pass
    agent_ready = bool(launch.get("agentReady", launch.get("ok")))
    ok = (
        bool(info)
        and bool(chrome_info)
        and bool(ext.get("ok"))
        and bool(launch.get("ok"))
        and agent_ready
        and same_browser
        and probe_ok
    )
    data = {
        "port": args.port,
        "chrome_port": CHROME_PORT,
        "devtools_reachable": bool(info),
        "target_devtools_reachable": bool(chrome_info),
        "proxy_matches_target": same_browser,
        "tab_count": sum(1 for t in tabs if t.get("type") == "page"),
        "owned_tab_count": owned,
        "version_info": _fields(info or {}, "Browser", "Protocol-Version"),
        "managedExtension": ext,
        "launch": _fields(launch, "ok", "agentReady", "port", "missingAgentFlags", "visibleMode", "headless"),
        "extension_target_count": extension_count,
        "target_probe": {"ok": probe_ok},
        "transport": "direct-cdp",
    }
    if args.live_port is not None:
        data["live"] = _fields(live.live_status(args.live_port), "ok", "port", "status")
        data["live_link"] = _fields(live.live_link_status(args.live_port), "ok", "port", "session_count")
    recovery = "br bridge-up --force-restart" if launch.get("ok") and not agent_ready else "br bridge-up"
    if info and chrome_info and not (same_browser and probe_ok):
        error_class = "browser_endpoint_mismatch" if not same_browser else "target_probe_failed"
        symptoms = ["verify managed bridge and browser identity before acting"]
    elif not ext.get("ok"):
        error_class = ext["error"]
        symptoms = ["check managed extension"]
    else:
        error_class = "stale_launch_flags" if launch.get("ok") and not agent_ready else "bridge_not_ready"
        symptoms = launch.get("missingAgentFlags") or ["managed Chrome or CDP endpoint unavailable"]
    failure = None if ok else {"error_class": error_class, "symptoms": symptoms, "recovery": {"command": recovery}}
    return emit(
        make(
            ok,
            "bridge-health",
            "bridge reachable" if ok else "bridge not ready",
            data=data,
            failure=failure,
        ),
    )


def cmd_chrome_visibility(args: argparse.Namespace) -> int:
    command = getattr(args, "command", "chrome-hide")
    visible = command == "chrome-show"
    label = getattr(args, "label", None)
    port = CHROME_PORT
    if label:
        from agent_browser.instances import load_instances, running_port_for_label

        instance_port = running_port_for_label(label)
        if instance_port:
            if load_instances().get(label, {}).get("headless"):
                return fail(
                    command,
                    "headless instance has no window",
                    error_class="headless_instance",
                    recovery="br instance-list",
                )
            port = instance_port
        elif label != "managed":
            return fail(
                command,
                f"no running instance for label '{label}'",
                error_class="instance_not_running",
                recovery="br instance-list",
            )
    result = bridge.set_chrome_visible(port, visible=visible)
    ok = bool(result.get("ok"))
    if ok and port == CHROME_PORT:
        bridge._persist_user_visible(visible)
    failure = (
        None
        if ok
        else {
            "error_class": "chrome_window_not_found",
            "symptoms": [str(result.get("error") or "managed Chrome window not found")],
            "recovery": {"command": "br bridge-up"},
        }
    )
    summary = ("chrome shown" if visible else "chrome hidden") if ok else "chrome visibility failed"
    return emit(make(ok, command, summary, data=result, failure=failure))
