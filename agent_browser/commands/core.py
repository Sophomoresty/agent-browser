from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from agent_browser import bridge, cdp, live
from agent_browser.config import ARTIFACT_DIR, BRIDGE_PORT, CHROME_PORT, LIVE_PORT, STATE_DIR
from agent_browser.cookies import live_cookie_rows, read_user_cookie_rows, rows_to_cdp_cookies, write_cdp_cookies
from agent_browser.downloads import browser_download, default_output
from agent_browser.envelope import emit, fail, make
from agent_browser.state import read_owned_tabs, write_owned_tabs


def cmd_schema(args: argparse.Namespace) -> int:
    commands = ["doctor", "schema", "self-test", "audit", "bridge-up", "bridge-health", "live start", "live sessions", "live cookies", "cookie-sync", "sync-user-session", "download", "tabs-cleanup", "browser-hygiene", "browser-cdp-command", "task open-observe", "task extract", "task download", "observe", "act", "open-and-scan", "page-fetch", "wait-page"]
    return emit(make(True, "schema", "agent-browser command schema", data={"commands": commands, "schema": "ab.envelope.v1"}), compact=args.compact)


def cmd_doctor(args: argparse.Namespace) -> int:
    ext = bridge._windows_extension_dir()
    data = {"stateDir": str(STATE_DIR), "artifactDir": str(ARTIFACT_DIR), "bridgePort": BRIDGE_PORT, "chromePort": CHROME_PORT, "devtoolsReachable": bool(cdp.version(BRIDGE_PORT)), "tabCount": len(cdp.tabs(BRIDGE_PORT)), "managedExtension": ext}
    return emit(make(True, "doctor", "doctor completed", data=data, next_command="agent-browser-cli bridge-up --compact" if not data["devtoolsReachable"] else None), compact=args.compact)


def cmd_self_test(args: argparse.Namespace) -> int:
    checks = [{"name": "state_dir_parent", "ok": STATE_DIR.parent.exists()}, {"name": "package_facade", "ok": Path(__file__).exists()}, {"name": "pyproject", "ok": (Path(__file__).resolve().parents[2] / "pyproject.toml").exists()}]
    ok = all(c["ok"] for c in checks)
    return emit(make(ok, "self-test", f"{sum(c['ok'] for c in checks)}/{len(checks)} checks passed", data={"checks": checks}), compact=args.compact)


def cmd_audit(args: argparse.Namespace) -> int:
    return emit(make(True, "audit", "audit completed", data={"bridgeReady": bool(cdp.version(BRIDGE_PORT)), "lineLimitPolicy": "new package modules <800 lines", "legacySingleFile": "compat only"}), compact=args.compact)


def cmd_bridge_up(args: argparse.Namespace) -> int:
    state = bridge.ensure_bridge(args.port, chrome_port=args.chrome_port, force_restart=bool(getattr(args, "force_restart", False)))
    live_state = live.start_live_bridge(args.live_port)
    state["live"] = live_state
    return emit(make(bool(state.get("ok")), "bridge-up", "managed Chrome bridge ready" if state.get("ok") else "bridge not ready", data=state, next_command="agent-browser-cli bridge-health --compact"), compact=args.compact)


def cmd_bridge_health(args: argparse.Namespace) -> int:
    info = cdp.version(args.port)
    tabs = cdp.tabs(args.port)
    live_state = live.live_status(args.live_port)
    live_link = live.live_link_status(args.live_port)
    chrome_info = cdp.version(CHROME_PORT)
    ext = bridge._windows_extension_dir()
    target_info = None
    ext_targets = []
    if info and info.get("webSocketDebuggerUrl"):
        target_info = cdp.node_cdp_call(info["webSocketDebuggerUrl"], "Target.getTargets", {}, timeout=10)
        target_infos = target_info.get("response", {}).get("result", {}).get("targetInfos", []) if target_info.get("ok") else []
        ext_targets = [t for t in target_infos if t.get("url", "").startswith("chrome-extension://") or t.get("type") in {"service_worker", "background_page"}]
    ok = bool(info) and bool(chrome_info) and bool(ext.get("ok"))
    data = {"port": args.port, "chrome_port": CHROME_PORT, "devtools_reachable": bool(info), "target_devtools_reachable": bool(chrome_info), "proxy_matches_target": bool(info and chrome_info and info.get("Browser") == chrome_info.get("Browser")), "tab_count": len(tabs), "version_info": info, "target_version_info": chrome_info, "managedExtension": ext, "extension_target_count": len(ext_targets), "extension_targets": ext_targets[:5], "target_probe": target_info, "live": live_state, "live_link": live_link}
    return emit(make(ok, "bridge-health", "bridge reachable" if ok else "bridge not ready", data=data, next_command=None if ok and live_state.get("ok") else "agent-browser-cli bridge-up --compact"), compact=args.compact)


def cmd_browser_cdp_command(args: argparse.Namespace) -> int:
    info = cdp.version(args.port)
    if not info or not info.get("webSocketDebuggerUrl"):
        return fail("browser-cdp-command", "bridge_not_ready", error_class="bridge_not_ready", recovery="agent-browser-cli bridge-up --compact", compact=args.compact)
    params = json.loads(args.params_json or "{}")
    result = cdp.node_cdp_call(info["webSocketDebuggerUrl"], args.method, params, timeout=args.timeout)
    return emit(make(bool(result.get("ok")), "browser-cdp-command", args.method, data=result), compact=args.compact)


def cmd_tabs_cleanup(args: argparse.Namespace) -> int:
    tabs = cdp.tabs(args.port)
    owned = set(read_owned_tabs())
    to_close = []
    for tab in tabs:
        tid = tab.get("id", "")
        url = tab.get("url", "")
        if args.url_pattern and args.url_pattern not in url:
            continue
        if tid in owned or args.include_unowned or url in ("about:blank", "chrome://newtab/"):
            to_close.append(tab)
    closed = 0
    if args.execute:
        for tab in to_close:
            if cdp.close_tab(args.port, tab.get("id", "")):
                closed += 1
        write_owned_tabs([tid for tid in owned if tid not in {t.get("id") for t in to_close}])
    return emit(make(True, "tabs-cleanup", "tabs cleanup planned" if not args.execute else "tabs cleanup executed", data={"mode": "execute" if args.execute else "dry-run", "would_close_count": len(to_close), "closed_count": closed, "total_tabs": len(tabs), "would_close": [{"id": t.get("id"), "url": t.get("url", "")[:160]} for t in to_close[:20]] if not args.execute else []}), compact=args.compact)


def cmd_cookie_sync(args: argparse.Namespace) -> int:
    source = "sqlite"
    rows = live_cookie_rows(args.domain, port=args.live_port, limit=args.limit) if args.source in {"auto", "live"} else {"ok": False}
    if not rows.get("ok") or (not rows.get("count") and args.source == "auto"):
        rows = read_user_cookie_rows(args.domain, limit=args.limit, include_values=bool(args.execute))
    else:
        source = "live"
    if not rows.get("ok"):
        return emit(make(False, "cookie-sync", "cookie source unavailable", data=rows, failure={"error_class": "auth_state_missing", "symptoms": [rows.get("error", "")], "recovery": None}), compact=args.compact)
    summary = {k: v for k, v in rows.items() if k != "cookies"}
    summary["cookie_names"] = [c["name"] for c in rows.get("cookies", [])[:50]]
    summary["execute"] = bool(args.execute)
    summary["sourceMode"] = source
    if not args.execute:
        summary["note"] = "dry-run only; run --execute to write via CDP"
        return emit(make(True, "cookie-sync", "cookie sync dry-run ready", data=summary, next_command=f"agent-browser-cli cookie-sync --domain {args.domain or '<domain>'} --execute --compact"), compact=args.compact)
    bridge_state = bridge.ensure_bridge(BRIDGE_PORT, chrome_port=CHROME_PORT)
    summary["bridgeReady"] = bool(bridge_state.get("ok"))
    if not bridge_state.get("ok") or not bridge_state.get("ws_endpoint"):
        return emit(make(False, "cookie-sync", "managed bridge unavailable", data=summary, failure={"error_class": "bridge_not_ready", "symptoms": ["CDP bridge is not reachable"], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)
    decryptable = rows_to_cdp_cookies(rows.get("cookies", []), limit=min(args.limit, 300))
    summary["decryptable_count"] = len(decryptable)
    if not decryptable:
        return emit(make(False, "cookie-sync", "no decryptable cookies to write", data=summary, failure={"error_class": "cookie_decrypt_unavailable", "symptoms": ["Chrome cookie values are unavailable, likely app-bound encrypted or locked source profile"], "recovery": {"command": "agent-browser-cli cookie-sync --domain <domain> --dry-run --compact"}}), compact=args.compact)
    write = write_cdp_cookies(decryptable, ws_url=bridge_state["ws_endpoint"], timeout=20)
    summary["write"] = {k: v for k, v in write.items() if k != "response"}
    return emit(make(bool(write.get("ok")), "cookie-sync", "cookie sync executed" if write.get("ok") else "cookie sync write failed", data=summary, failure=None if write.get("ok") else {"error_class": "cookie_write_failed", "symptoms": [write.get("error", "")], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)


def cmd_download(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser() if args.output else default_output(args.filename)
    result = browser_download(args.url, output, port=args.port, timeout=args.timeout)
    return emit(make(bool(result.get("ok")), "download", "download landed" if result.get("ok") else "download failed", data=result, artifacts=[{"path": result.get("path")}] if result.get("ok") else [], failure=None if result.get("ok") else {"error_class": "download_not_landed", "symptoms": [result.get("error", "")], "recovery": None}), compact=args.compact)


def cmd_task(args: argparse.Namespace) -> int:
    if args.task_command == "download":
        args.output = str(Path(args.out_dir).expanduser() / args.filename) if args.out_dir and args.filename else args.output
        return cmd_download(args)
    if args.task_command in {"open-observe", "extract"}:
        return emit(make(True, f"task.{args.task_command}", "task delegated to legacy browser bridge", data={"url": getattr(args, "url", None), "legacyCompatible": True}, next_command="agent-browser-cli observe --compact"), compact=args.compact)
    raise RuntimeError(args.task_command)


def cmd_live(args: argparse.Namespace) -> int:
    if args.live_command == "start":
        result = live.start_live_bridge(args.port)
        return emit(make(bool(result.get("ok")), "live.start", "live bridge ready" if result.get("ok") else "live bridge failed", data=result), compact=args.compact)
    if args.live_command == "sessions":
        result = live.live_sessions(args.port)
        return emit(make(bool(result.get("ok")), "live.sessions", "live sessions listed" if result.get("ok") else "live sessions unavailable", data=result), compact=args.compact)
    if args.live_command == "cookies":
        result = live_cookie_rows(args.domain, port=args.port, limit=args.limit)
        summary = {k: v for k, v in result.items() if k != "cookies"}
        summary["cookie_names"] = [c.get("name") for c in result.get("cookies", [])[:50]]
        return emit(make(bool(result.get("ok")), "live.cookies", "live cookies listed" if result.get("ok") else "live cookies unavailable", data=summary), compact=args.compact)
    raise RuntimeError(args.live_command)


def cmd_observe(args: argparse.Namespace) -> int:
    return emit(make(True, "observe", "observe placeholder uses bridge-health", data={"bridgeReady": bool(cdp.version(args.port)), "tabs": cdp.tabs(args.port)[: args.limit]}), compact=args.compact)


def cmd_act(args: argparse.Namespace) -> int:
    return emit(make(False, "act", "act requires legacy ref action selection", data={"action": args.action}, failure={"error_class": "action_needs_ref", "symptoms": ["use legacy click/fill or observe refs first"], "recovery": {"command": "agent-browser-cli observe --compact"}}), compact=args.compact)
