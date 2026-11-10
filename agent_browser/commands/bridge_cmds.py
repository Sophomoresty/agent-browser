from __future__ import annotations

import argparse
import json

from agent_browser import bridge, cdp, cdp_session, live
from agent_browser.config import CHROME_PORT, IS_DARWIN
from agent_browser.envelope import emit, fail, make
from agent_browser.target_lifecycle import owned_view


def cmd_bridge_up(args: argparse.Namespace) -> int:
    stealth_requested = bool(getattr(args, "stealth", False))
    visible = False if IS_DARWIN else not bool(getattr(args, "hidden", False))
    if bool(getattr(args, "hidden", False)):
        visible = False
    if bool(getattr(args, "visible", False)):
        visible = True
    state = bridge.ensure_bridge(
        args.port,
        chrome_port=args.chrome_port,
        force_restart=bool(getattr(args, "force_restart", False)),
        visible=visible,
        stealth=stealth_requested,
    )
    live_state = live.start_live_bridge(args.live_port)
    state["live"] = live_state
    session_state = cdp_session.ensure_session(
        port=cdp_session.CDP_SESSION_PORT,
        target_port=args.port,
        force_restart=bool(getattr(args, "force_restart", False)),
    )
    state["cdpSession"] = session_state
    launch = bridge.chrome_launch_diagnostics(args.chrome_port)
    state["launchDiagnostics"] = launch
    agent_ready = bool(launch.get("agentReady", launch.get("ok")))
    stealth_ready = bool(launch.get("stealthReady"))
    hide_state = state.get("hide") if isinstance(state.get("hide"), dict) else {}
    hide_ready = bool(getattr(args, "visible", False) or not hide_state or hide_state.get("ok"))
    ok = (
        bool(state.get("ok"))
        and bool(session_state.get("ok"))
        and agent_ready
        and (not stealth_requested or stealth_ready)
        and hide_ready
    )
    if isinstance(state.get("stealth"), dict):
        state["stealth"]["active"] = bool(stealth_requested and stealth_ready)
    recovery = (
        "agent-browser-cli bridge-up --force-restart --stealth "
        if stealth_requested
        else "agent-browser-cli bridge-up --force-restart "
    )
    missing = (
        launch.get("missingStealthFlags")
        if stealth_requested and not stealth_ready
        else launch.get("missingAgentFlags")
    )
    error_class = (
        "chrome_window_not_hidden"
        if not hide_ready
        else ("stale_launch_flags" if launch.get("ok") else "bridge_not_ready")
    )
    symptoms = (
        [str(hide_state.get("error") or "managed Chrome window hide failed")]
        if not hide_ready
        else (missing or [str(session_state.get("error") or "managed Chrome launch diagnostics not ready")])
    )
    failure = None if ok else {"error_class": error_class, "symptoms": symptoms, "recovery": {"command": recovery}}
    return emit(
        make(
            ok,
            "bridge-up",
            "managed Chrome bridge ready" if ok else "bridge not ready",
            data=state,
            next_command="agent-browser-cli bridge-health " if ok else recovery,
            failure=failure,
        ),
        compact=args.compact,
    )


def cmd_bridge_health(args: argparse.Namespace) -> int:
    info = cdp.version(args.port)
    tabs = cdp.tabs(args.port)
    live_state = live.live_status(args.live_port)
    live_link = live.live_link_status(args.live_port)
    session_state = cdp_session.status()
    chrome_info = cdp.version(CHROME_PORT)
    ext = bridge._windows_extension_dir()
    launch = bridge.chrome_launch_diagnostics(CHROME_PORT)
    owned = owned_view(args.port)["owned"] if info else []
    target_info = None
    ext_targets = []
    if info and info.get("webSocketDebuggerUrl"):
        target_info = cdp.node_cdp_call(info["webSocketDebuggerUrl"], "Target.getTargets", {}, timeout=10)
        target_infos = (
            target_info.get("response", {}).get("result", {}).get("targetInfos", []) if target_info.get("ok") else []
        )
        ext_targets = [
            t
            for t in target_infos
            if t.get("url", "").startswith("chrome-extension://")
            or t.get("type") in {"service_worker", "background_page"}
        ]
    agent_ready = bool(launch.get("agentReady", launch.get("ok")))
    session_target_port = (
        int(session_state.get("targetPort") or session_state.get("target_port") or 0) if session_state.get("ok") else 0
    )
    session_port_ok = bool(session_state.get("ok")) and session_target_port == int(args.port)
    ok = (
        bool(info)
        and bool(chrome_info)
        and bool(ext.get("ok"))
        and bool(launch.get("ok"))
        and agent_ready
        and session_port_ok
    )
    data = {
        "port": args.port,
        "chrome_port": CHROME_PORT,
        "devtools_reachable": bool(info),
        "target_devtools_reachable": bool(chrome_info),
        "proxy_matches_target": bool(info and chrome_info and info.get("Browser") == chrome_info.get("Browser")),
        "tab_count": len(tabs),
        "owned_tab_count": len(owned),
        "version_info": info,
        "target_version_info": chrome_info,
        "managedExtension": ext,
        "launch": launch,
        "extension_target_count": len(ext_targets),
        "extension_targets": ext_targets[:5],
        "target_probe": target_info,
        "live": live_state,
        "live_link": live_link,
        "cdpSession": session_state,
        "cdpSessionTargetPortOk": session_port_ok,
    }
    recovery = (
        "agent-browser-cli bridge-up --force-restart "
        if (session_state.get("ok") and not session_port_ok) or (launch.get("ok") and not agent_ready)
        else "agent-browser-cli bridge-up "
    )
    if session_state.get("ok") and not session_port_ok:
        error_class = "cdp_session_target_port_mismatch"
        symptoms = [f"cdp session targetPort={session_target_port} expected={int(args.port)}"]
    else:
        error_class = "stale_launch_flags" if launch.get("ok") and not agent_ready else "bridge_not_ready"
        symptoms = launch.get("missingAgentFlags") or ["bridge, target Chrome, extension, or live link is not ready"]
    failure = None if ok else {"error_class": error_class, "symptoms": symptoms, "recovery": {"command": recovery}}
    return emit(
        make(
            ok,
            "bridge-health",
            "bridge reachable" if ok else "bridge not ready",
            data=data,
            next_command=None if ok and live_state.get("ok") else recovery,
            failure=failure,
        ),
        compact=args.compact,
    )


def cmd_browser_cdp_command(args: argparse.Namespace) -> int:
    from agent_browser.config import BRIDGE_PORT

    port = int(getattr(args, "port", CHROME_PORT) or CHROME_PORT)
    # Facade shim 19222 has no Page/DOM/Target domains. Prefer Chrome 19221
    # unless the caller named a non-bridge port (instance CDP).
    if port == BRIDGE_PORT:
        port = CHROME_PORT
    info = cdp.version(port)
    if not info or not info.get("webSocketDebuggerUrl"):
        return fail(
            "browser-cdp-command",
            "bridge_not_ready",
            error_class="bridge_not_ready",
            recovery="agent-browser-cli bridge-up ",
            compact=args.compact,
        )
    raw = args.params_json or "{}"
    params = None
    try:
        params = json.loads(raw)
    except json.JSONDecodeError:
        from pathlib import Path

        candidate = Path(raw)
        if candidate.is_file():
            try:
                params = json.loads(candidate.read_text())
            except json.JSONDecodeError:
                params = None
    if not isinstance(params, dict):
        return fail(
            "browser-cdp-command",
            "params_json_invalid",
            error_class="invalid_args",
            recovery='--params-json \'{"name":"sso"}\' or a JSON file path',
            compact=args.compact,
        )
    result = cdp.node_cdp_call(info["webSocketDebuggerUrl"], args.method, params, timeout=args.timeout)
    if isinstance(result, dict):
        result = {**result, "cdpPort": port}
    return emit(make(bool(result.get("ok")), "browser-cdp-command", args.method, data=result), compact=args.compact)


def cmd_chrome_visibility(args: argparse.Namespace) -> int:
    visible = getattr(args, "command", "chrome-hide") == "chrome-show"
    label = getattr(args, "label", None)
    port = CHROME_PORT
    if label:
        from agent_browser.instances import running_port_for_label

        inst_port = running_port_for_label(label)
        if inst_port:
            port = inst_port
        elif label not in (None, "managed"):
            return fail(
                getattr(args, "command", "chrome-visibility"),
                f"no running instance for label '{label}'",
                error_class="instance_not_running",
                recovery="agent-browser-cli instance-list ",
                compact=args.compact,
            )
    result = bridge.set_chrome_visible(port, visible=visible)
    ok = bool(result.get("ok"))
    if ok and port == CHROME_PORT:
        from ..state import read_bridge_state, write_bridge_state
        state = read_bridge_state()
        state["user_visible"] = visible
        write_bridge_state(state)
    summary = ("chrome shown" if visible else "chrome hidden") if ok else "chrome visibility failed"
    return emit(
        make(
            ok,
            getattr(args, "command", "chrome-visibility"),
            summary,
            data=result,
            failure=None
            if ok
            else {
                "error_class": "chrome_window_not_found",
                "symptoms": [str(result.get("error") or "managed Chrome window not found")],
                "recovery": {"command": "agent-browser-cli bridge-up "},
            },
        ),
        compact=args.compact,
    )
