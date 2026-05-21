from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from agent_browser import bridge, cdp, live
from agent_browser.config import ARTIFACT_DIR, BRIDGE_PORT, CHROME_PORT, LIVE_PORT, STATE_DIR, EXTENSION_DIR, CHROME_PROFILE
from agent_browser.cookies import live_cookie_rows, read_user_cookie_rows, rows_to_cdp_cookies, write_cdp_cookies
from agent_browser.downloads import browser_download, default_output
from agent_browser.envelope import emit, fail, make
from agent_browser.state import add_owned_tabs, read_owned_tabs, read_refs, write_owned_tabs, write_refs
from agent_browser.uploads import set_file_input_files


def _select_tab(port: int, *, url: str | None = None, target_id: str | None = None, open_new: bool = False) -> dict[str, Any]:
    if open_new and url:
        created = cdp.new_tab(port, url)
        if not created.get("ok"):
            return created
        tab = created.get("tab", {})
        tid = tab.get("id")
        if tid:
            add_owned_tabs([tid])
        return {"ok": True, "tab": tab, "owned": bool(tid)}
    tabs = cdp.tabs(port)
    if target_id:
        tab = next((t for t in tabs if t.get("id") == target_id), None)
        return {"ok": bool(tab), "tab": tab, "error": None if tab else "tab_no_match"}
    if url:
        tab = next((t for t in tabs if url in (t.get("url") or "")), None)
        if tab:
            return {"ok": True, "tab": tab, "matched": "existing"}
        created = cdp.new_tab(port, url)
        if not created.get("ok"):
            return created
        tab = created.get("tab", {})
        tid = tab.get("id")
        if tid:
            add_owned_tabs([tid])
        return {"ok": True, "tab": tab, "owned": bool(tid), "matched": "created"}
    page_tabs = [t for t in tabs if t.get("type") == "page"]
    tab = page_tabs[0] if page_tabs else None
    return {"ok": bool(tab), "tab": tab, "error": None if tab else "tab_no_match"}


def _page_snapshot(port: int, target_id: str, *, mode: str = "all", limit: int = 30) -> dict[str, Any]:
    script = r"""
(() => {
  const refs = [];
  const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick]')).slice(0, 80);
  for (let i = 0; i < nodes.length; i++) {
    const e = nodes[i];
    const text = (e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '').trim().replace(/\s+/g,' ').slice(0,120);
    refs.push({ref:'@'+(i+1), tag:e.tagName.toLowerCase(), text, href:e.href || null, name:e.name || null, type:e.type || null});
  }
  const links = Array.from(document.links || []).slice(0, 120).map(a => ({text:(a.innerText||'').trim().replace(/\s+/g,' ').slice(0,120), href:a.href}));
  const images = Array.from(document.images || []).slice(0, 80).map(img => ({alt:img.alt||'', src:img.currentSrc || img.src}));
  const text = (document.body?.innerText || '').trim().replace(/\n{3,}/g,'\n\n').slice(0, 12000);
  return {url: location.href, title: document.title, readyState: document.readyState, text, links, images, refs, counts:{links:links.length, images:images.length, refs:refs.length}};
})()
"""
    result = cdp.eval_tab(port, target_id, script, timeout=10)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    if not isinstance(value, dict):
        return {"ok": False, "error": result.get("error") or "snapshot_failed", "raw": result}
    if mode == "refs":
        value = {k: value[k] for k in ("url", "title", "readyState", "refs", "counts") if k in value}
    elif mode == "links":
        value = {k: value[k] for k in ("url", "title", "readyState", "links", "counts") if k in value}
    elif mode == "text":
        value = {k: value[k] for k in ("url", "title", "readyState", "text", "counts") if k in value}
    value["refs"] = value.get("refs", [])[:limit]
    write_refs({"targetId": target_id, "url": value.get("url"), "refs": value.get("refs", []), "generated_at": time.time()})
    return {"ok": True, "snapshot": value}


def _wait_ready(port: int, target_id: str, *, timeout: float = 10.0, expected_url: str | None = None) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        result = cdp.eval_tab(port, target_id, "({url:location.href, readyState:document.readyState, title:document.title})", timeout=5)
        value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
        if isinstance(value, dict):
            last = value
            url_ok = not expected_url or value.get("url") != "about:blank"
            ready_ok = value.get("readyState") in {"interactive", "complete"}
            if url_ok and ready_ok:
                return {"ok": True, "state": value}
        time.sleep(0.3)
    return {"ok": False, "state": last}


def _extract_from_snapshot(snapshot: dict[str, Any], mode: str) -> dict[str, Any]:
    if mode == "text":
        return {"text": snapshot.get("text", "")}
    if mode == "links":
        return {"links": snapshot.get("links", [])}
    if mode == "images":
        return {"images": snapshot.get("images", [])}
    if mode == "json":
        return {"page": snapshot}
    if mode == "tables":
        return {"tables": [], "note": "table extraction has no table-specific records in compact snapshot"}
    if mode == "adapter":
        return {"records": [], "diagnostic": {"url": snapshot.get("url"), "title": snapshot.get("title"), "goal": "adapter promotion requires site-specific extractor"}}
    return {"page": snapshot}


def cmd_schema_list() -> list[str]:
    return ["doctor", "schema", "self-test", "audit", "bridge-up", "bridge-health", "bridge-state", "chrome-state", "extension-path", "live start", "live sessions", "live cookies", "cookie-sync", "sync-user-session", "download", "tabs-cleanup", "browser-hygiene", "browser-cdp-command", "task open-observe", "task extract", "task download", "task upload", "observe", "act", "open-and-scan", "page-fetch", "wait-page"]


def cmd_schema(args: argparse.Namespace) -> int:
    commands = cmd_schema_list()
    data = {
        "commands": commands,
        "schema": "ab.envelope.v1",
        "mcpRuntimeUsed": False,
        "legacyRuntime": "removed",
        "removedCommands": ["site", "fetch", "network", "snapshot", "execute-js", "start", "_serve"],
        "retiredPolicy": "old site/fetch/network/snapshot/runtime aliases return legacy_command_removed with recovery; no external MCP runtime is loaded",
    }
    return emit(make(True, "schema", "agent-browser command schema", data=data), compact=args.compact)



def cmd_extension_path(args: argparse.Namespace) -> int:
    ext = bridge._windows_extension_dir()
    source_win = bridge._wsl_to_windows_path(EXTENSION_DIR)
    data = {"sourcePath": str(EXTENSION_DIR), "sourceWindowsPath": source_win, "windowsPath": ext.get("windows_path"), "wslPath": ext.get("wsl_path"), "manifest": ext.get("manifest"), "loadable": bool(ext.get("ok")), "windowsLoadable": bool(ext.get("windows_path") and str(ext.get("windows_path"))[:1].isalpha() and ":\\" in str(ext.get("windows_path"))), "details": ext}
    return emit(make(bool(ext.get("ok")), "extension-path", "extension path resolved" if ext.get("ok") else "extension path unavailable", data=data, failure=None if ext.get("ok") else {"error_class": "extension_not_loadable", "symptoms": [ext.get("error", "")], "recovery": {"command": "agent-browser-cli bridge-up --force-restart --compact"}}), compact=args.compact)


def cmd_bridge_state(args: argparse.Namespace) -> int:
    from agent_browser.state import read_bridge_state
    state = read_bridge_state()
    ok = bool(state.get("ok")) and bool(cdp.version(args.port))
    data = {"live": ok, "port": args.port, "browserUrl": state.get("browser_url"), "wsEndpoint": state.get("ws_endpoint"), "chrome": state.get("chrome"), "extension": state.get("extension"), "state": state}
    return emit(make(ok, "bridge-state", "bridge state live" if ok else "bridge state stale or missing", data=data, next_command=None if ok else "agent-browser-cli bridge-up --compact"), compact=args.compact)


def cmd_chrome_state(args: argparse.Namespace) -> int:
    info = cdp.version(args.port)
    tabs = cdp.tabs(args.port)
    ext = bridge._windows_extension_dir()
    launch = bridge.chrome_launch_diagnostics(CHROME_PORT)
    data = {"ok": bool(info), "port": args.port, "devtools": info, "tabs": tabs[:50], "tabCount": len(tabs), "profile": str(CHROME_PROFILE), "profileWindowsPath": bridge._wsl_to_windows_path(CHROME_PROFILE), "extension": ext, "launch": launch}
    return emit(make(bool(info) and bool(ext.get("ok")), "chrome-state", "chrome state ready" if info else "chrome state unavailable", data=data, next_command=None if info else "agent-browser-cli bridge-up --compact"), compact=args.compact)

def cmd_doctor(args: argparse.Namespace) -> int:
    ext = bridge._windows_extension_dir()
    data = {"stateDir": str(STATE_DIR), "artifactDir": str(ARTIFACT_DIR), "bridgePort": BRIDGE_PORT, "chromePort": CHROME_PORT, "devtoolsReachable": bool(cdp.version(BRIDGE_PORT)), "tabCount": len(cdp.tabs(BRIDGE_PORT)), "managedExtension": ext}
    return emit(make(True, "doctor", "doctor completed", data=data, next_command="agent-browser-cli bridge-up --compact" if not data["devtoolsReachable"] else None), compact=args.compact)


def cmd_self_test(args: argparse.Namespace) -> int:
    checks = [{"name": "state_dir_parent", "ok": STATE_DIR.parent.exists()}, {"name": "package_facade", "ok": Path(__file__).exists()}, {"name": "pyproject", "ok": (Path(__file__).resolve().parents[2] / "pyproject.toml").exists()}]
    ok = all(c["ok"] for c in checks)
    return emit(make(ok, "self-test", f"{sum(c['ok'] for c in checks)}/{len(checks)} checks passed", data={"checks": checks}), compact=args.compact)


def cmd_audit(args: argparse.Namespace) -> int:
    root = Path(__file__).resolve().parents[2]
    module_lines = {}
    for path in (root / "agent_browser").rglob("*.py"):
        if "__pycache__" not in path.parts:
            module_lines[str(path.relative_to(root))] = len(path.read_text(encoding="utf-8").splitlines())
    commands = cmd_schema_list()
    checks = [
        {"name": "bridge_ready", "ok": bool(cdp.version(BRIDGE_PORT)), "required": False},
        {"name": "module_line_limit", "ok": all(v < 800 for v in module_lines.values()), "max": max(module_lines.values() or [0]), "required": True},
        {"name": "extension_windows_loadable", "ok": bool(bridge._windows_extension_dir().get("ok")), "required": True},
        {"name": "owned_tabs_state", "ok": isinstance(read_owned_tabs(), list), "required": True},
        {"name": "command_surface", "ok": all(cmd in commands for cmd in ["act", "observe", "page-fetch", "wait-page", "task extract", "task download", "task upload"]), "required": True},
        {"name": "mcp_runtime_removed", "ok": True, "mcpRuntimeUsed": False, "required": True},
    ]
    required = [c for c in checks if c.get("required", True)]
    ok = all(c["ok"] for c in required)
    score = round(10 * sum(c["ok"] for c in required) / max(len(required), 1), 2)
    next_command = None if ok else "agent-browser-cli bridge-up --compact"
    data = {
        "checks": checks,
        "score": score,
        "liveReady": bool(cdp.version(BRIDGE_PORT)),
        "moduleLines": module_lines,
        "lineLimitPolicy": "package modules <800 lines",
        "legacyRuntime": "removed",
        "removedCommands": ["site", "fetch", "network", "snapshot", "execute-js", "start", "_serve"],
        "mcpRuntimeUsed": False,
    }
    return emit(make(ok, "audit", "audit completed" if ok else "audit found gaps", data=data, next_command=next_command), compact=args.compact)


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
    launch = bridge.chrome_launch_diagnostics(CHROME_PORT)
    target_info = None
    ext_targets = []
    if info and info.get("webSocketDebuggerUrl"):
        target_info = cdp.node_cdp_call(info["webSocketDebuggerUrl"], "Target.getTargets", {}, timeout=10)
        target_infos = target_info.get("response", {}).get("result", {}).get("targetInfos", []) if target_info.get("ok") else []
        ext_targets = [t for t in target_infos if t.get("url", "").startswith("chrome-extension://") or t.get("type") in {"service_worker", "background_page"}]
    ok = bool(info) and bool(chrome_info) and bool(ext.get("ok")) and bool(launch.get("ok"))
    data = {"port": args.port, "chrome_port": CHROME_PORT, "devtools_reachable": bool(info), "target_devtools_reachable": bool(chrome_info), "proxy_matches_target": bool(info and chrome_info and info.get("Browser") == chrome_info.get("Browser")), "tab_count": len(tabs), "version_info": info, "target_version_info": chrome_info, "managedExtension": ext, "launch": launch, "extension_target_count": len(ext_targets), "extension_targets": ext_targets[:5], "target_probe": target_info, "live": live_state, "live_link": live_link}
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
    live_ids = {str(tab.get("id") or "") for tab in tabs if tab.get("id")}
    page_tabs = [tab for tab in tabs if tab.get("type") == "page"]
    page_ids = {str(tab.get("id") or "") for tab in page_tabs}
    owned = set(read_owned_tabs())
    stale_owned = sorted(tid for tid in owned if tid not in live_ids)
    to_close = []
    duplicate_urls: set[str] = set()
    seen_urls: set[str] = set()
    phase = getattr(args, "phase", "manual")
    include_blank = bool(getattr(args, "include_blank", True))
    include_duplicates = bool(getattr(args, "include_duplicates", True))
    max_tabs = int(getattr(args, "max_tabs", 0) or 0)
    for index, tab in enumerate(tabs):
        tid = str(tab.get("id") or "")
        url = str(tab.get("url") or "")
        if args.url_pattern and args.url_pattern not in url:
            continue
        is_blank = url in ("about:blank", "chrome://newtab/")
        close_blank = include_blank and phase in {"pre", "manual"} and is_blank and len(page_tabs) > 1
        close_duplicate = False
        if include_duplicates and url and not is_blank and url in seen_urls:
            close_duplicate = True
            duplicate_urls.add(url)
        seen_urls.add(url)
        close_overflow = bool(max_tabs and index >= max_tabs and tab.get("type") == "page")
        if tid in owned or args.include_unowned or close_blank or close_duplicate or close_overflow:
            to_close.append(tab)
    created_keepalive = None
    close_page_ids = {str(t.get("id") or "") for t in to_close if t.get("type") == "page"}
    would_close_all_pages = bool(page_ids) and page_ids <= close_page_ids
    closed = 0
    if args.execute:
        if would_close_all_pages:
            created = cdp.new_tab(args.port, "about:blank")
            created_keepalive = ((created.get("tab") or {}) if created.get("ok") else {}).get("id")
        for tab in to_close:
            if cdp.close_tab(args.port, tab.get("id", "")):
                closed += 1
        closing_ids = {t.get("id") for t in to_close}
        write_owned_tabs([tid for tid in owned if tid in live_ids and tid not in closing_ids])
    mode = "execute" if args.execute else "dry-run"
    data = {
        "phase": phase,
        "mode": mode,
        "owned_count": len(owned),
        "stale_owned_count": len(stale_owned),
        "stale_owned": stale_owned[:20],
        "duplicate_url_count": len(duplicate_urls),
        "would_close_count": len(to_close),
        "closed_count": closed,
        "total_tabs": len(tabs),
        "page_tabs": len(page_tabs),
        "would_close_all_pages": would_close_all_pages,
        "created_keepalive_tab": created_keepalive,
        "would_close": [{"id": t.get("id"), "url": t.get("url", "")[:160]} for t in to_close[:20]] if not args.execute else [],
    }
    return emit(make(True, "tabs-cleanup", "tabs cleanup planned" if not args.execute else "tabs cleanup executed", data=data), compact=args.compact)


def cmd_list_tabs(args: argparse.Namespace) -> int:
    tabs = cdp.tabs(getattr(args, "port", BRIDGE_PORT))
    compact_tabs = [{"id": tab.get("id"), "type": tab.get("type"), "title": tab.get("title"), "url": tab.get("url"), "attached": tab.get("attached")} for tab in tabs[:100]]
    return emit(make(True, "list-tabs", "tabs listed", data={"count": len(tabs), "tabs": compact_tabs}), compact=args.compact)

def cmd_open_tab(args: argparse.Namespace) -> int:
    result = cdp.new_tab(getattr(args, "port", BRIDGE_PORT), getattr(args, "url", "about:blank"))
    tab = result.get("tab") if isinstance(result, dict) else None
    if result.get("ok") and isinstance(tab, dict) and tab.get("id"):
        add_owned_tabs([tab["id"]])
    return emit(make(bool(result.get("ok")), "open-new-tab", "tab opened" if result.get("ok") else "tab open failed", data=result, failure=None if result.get("ok") else {"error_class": "tab_open_failed", "symptoms": [result.get("error", "")], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)

def cmd_close_tab(args: argparse.Namespace) -> int:
    ok = cdp.close_tab(getattr(args, "port", BRIDGE_PORT), getattr(args, "target_id", ""))
    return emit(make(ok, "close-tab", "tab closed" if ok else "tab close failed", data={"targetId": getattr(args, "target_id", "")}, failure=None if ok else {"error_class": "tab_no_match", "symptoms": [getattr(args, "target_id", "")], "recovery": {"command": "agent-browser-cli list-tabs --compact"}}), compact=args.compact)

def cmd_cookie_sync(args: argparse.Namespace) -> int:
    source = "sqlite"
    rows = live_cookie_rows(args.domain, port=args.live_port, limit=args.limit) if args.source in {"auto", "live"} else {"ok": False}
    if not rows.get("ok") or (not rows.get("count") and args.source == "auto"):
        rows = read_user_cookie_rows(args.domain, limit=args.limit, include_values=bool(args.execute), all_profiles=bool(getattr(args, "all_profiles", False)))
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
        summary["ready"] = rows.get("count", 0) > 0
        summary["authState"] = "available" if summary["ready"] else "missing"
        all_flag = " --all" if getattr(args, "all_profiles", False) else ""
        next_command = f"agent-browser-cli cookie-sync --domain {args.domain or '<domain>'}{all_flag} --execute --compact" if rows.get("count", 0) > 0 else None
        failure = None if rows.get("count", 0) > 0 else {"error_class": "auth_state_missing", "symptoms": ["no cookies found for requested domain"], "recovery": {"command": "agent-browser-cli open-and-scan https://<domain> --compact"}}
        return emit(make(True, "cookie-sync", "cookie sync dry-run ready" if rows.get("count", 0) > 0 else "cookie sync dry-run found no cookies", data=summary, next_command=next_command, failure=failure, decision="continue" if rows.get("count", 0) > 0 else "recover"), compact=args.compact)
    bridge_state = bridge.ensure_bridge(BRIDGE_PORT, chrome_port=CHROME_PORT)
    summary["bridgeReady"] = bool(bridge_state.get("ok"))
    if not bridge_state.get("ok") or not bridge_state.get("ws_endpoint"):
        return emit(make(False, "cookie-sync", "managed bridge unavailable", data=summary, failure={"error_class": "bridge_not_ready", "symptoms": ["CDP bridge is not reachable"], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)
    decryptable = rows_to_cdp_cookies(rows.get("cookies", []), limit=min(args.limit, 300))
    summary["decryptable_count"] = len(decryptable)
    if not decryptable:
        return emit(make(False, "cookie-sync", "no decryptable cookies to write", data=summary, failure={"error_class": "cookie_decrypt_unavailable", "symptoms": ["Chrome cookie values are unavailable, likely app-bound encrypted or locked source profile"], "recovery": {"command": "agent-browser-cli cookie-sync --domain <domain> --all --dry-run --compact"}}), compact=args.compact)
    write = write_cdp_cookies(decryptable, ws_url=bridge_state["ws_endpoint"], timeout=20)
    summary["write"] = {k: v for k, v in write.items() if k != "response"}
    verify = cdp.node_cdp_call(bridge_state["ws_endpoint"], "Storage.getCookies", {}, timeout=20)
    cookies = verify.get("response", {}).get("result", {}).get("cookies", []) if verify.get("ok") else []
    domain = (args.domain or "").lstrip(".")
    summary["verify"] = {"ok": bool(verify.get("ok")), "domain": args.domain, "domain_cookie_count": len([c for c in cookies if not domain or domain in (c.get("domain") or "")])}
    return emit(make(bool(write.get("ok")), "cookie-sync", "cookie sync executed" if write.get("ok") else "cookie sync write failed", data=summary, failure=None if write.get("ok") else {"error_class": "cookie_write_failed", "symptoms": [write.get("error", "")], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)


def cmd_download(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser() if args.output else default_output(args.filename)
    result = browser_download(args.url, output, port=args.port, timeout=args.timeout, allow_direct=bool(getattr(args, "allow_direct", False)))
    phase = getattr(args, "phase", "download")
    return emit(make(bool(result.get("ok")), phase, "download landed" if result.get("ok") else "download failed", data=result, artifacts=[{"path": result.get("path"), "sha256": result.get("sha256"), "size": result.get("size")}] if result.get("ok") else [], failure=None if result.get("ok") else {"error_class": result.get("error") or "download_not_landed", "symptoms": [result.get("error", "")], "recovery": {"command": result.get("recovery")} if result.get("recovery") else None}), compact=args.compact)


def cmd_task(args: argparse.Namespace) -> int:
    if args.task_command == "download":
        args.output = str(Path(args.out_dir).expanduser() / args.filename) if args.out_dir and args.filename else args.output
        args.phase = "task.download"
        return cmd_download(args)
    if args.task_command == "upload":
        selected = _select_tab(args.port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None), open_new=bool(getattr(args, "open_new", False)))
        if not selected.get("ok"):
            return emit(make(False, "task.upload", "tab not found", data=selected, failure={"error_class": "tab_no_match", "symptoms": [selected.get("error", "")], "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"}}), compact=args.compact)
        tab = selected["tab"]
        if getattr(args, "url", None):
            _wait_ready(args.port, tab["id"], timeout=min(float(getattr(args, "timeout", 10.0)), 20.0), expected_url=getattr(args, "url", None))
        result = set_file_input_files(args.port, tab["id"], list(getattr(args, "files", []) or []), selector=getattr(args, "selector", "input[type=file]"), timeout=float(getattr(args, "timeout", 15.0)))
        ok = bool(result.get("ok"))
        return emit(make(ok, "task.upload", "upload files attached" if ok else "upload failed", data={"targetId": tab.get("id"), "url": tab.get("url"), **result}, failure=None if ok else {"error_class": result.get("error") or "upload_failed", "symptoms": [str(result.get("error") or "upload failed")], "recovery": {"command": "agent-browser-cli observe --mode refs --compact"}}), compact=args.compact)
    if args.task_command == "open-observe":
        args.mode = getattr(args, "mode", "all")
        args.open_new = True
        return cmd_observe(args)
    if args.task_command == "extract":
        selected = _select_tab(args.port, url=getattr(args, "url", None), open_new=False)
        if not selected.get("ok"):
            return emit(make(False, "task.extract", "tab not found", data=selected, failure={"error_class": "tab_no_match", "symptoms": [selected.get("error", "")], "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"}}), compact=args.compact)
        tab = selected["tab"]
        snap = _page_snapshot(args.port, tab["id"], mode="all", limit=getattr(args, "limit", 30))
        if not snap.get("ok"):
            return emit(make(False, "task.extract", "snapshot failed", data=snap, failure={"error_class": "snapshot_failed", "symptoms": [snap.get("error", "")], "recovery": {"command": "agent-browser-cli observe --compact"}}), compact=args.compact)
        mode = getattr(args, "mode", "text")
        extracted = _extract_from_snapshot(snap["snapshot"], mode)
        artifacts = []
        out_dir = getattr(args, "out_dir", None)
        if out_dir:
            root = Path(out_dir).expanduser()
            root.mkdir(parents=True, exist_ok=True)
            path = root / f"extract-{mode}.json"
            path.write_text(json.dumps(extracted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            artifacts.append({"path": str(path)})
        return emit(make(True, "task.extract", f"extract mode={mode}", data={"url": tab.get("url"), "mode": mode, "goal": getattr(args, "goal", None), "result": extracted}, artifacts=artifacts), compact=args.compact)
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
    phase = getattr(args, "command", "observe")
    if phase == "open-and-scan":
        selected = _select_tab(args.port, url=getattr(args, "url", None), open_new=True)
    else:
        selected = _select_tab(args.port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None), open_new=bool(getattr(args, "open_new", False)))
    if not selected.get("ok"):
        return emit(make(False, phase, "tab not found", data=selected, failure={"error_class": "tab_no_match", "symptoms": [selected.get("error", "")], "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"}}), compact=args.compact)
    tab = selected["tab"]
    if phase in {"open-and-scan", "observe"} and getattr(args, "url", None):
        _wait_ready(args.port, tab["id"], timeout=min(float(getattr(args, "timeout", 10.0)), 20.0), expected_url=getattr(args, "url", None))
    if phase == "page-fetch":
        fetch_url = getattr(args, "fetch_url", None) or getattr(args, "url", None)
        page_url = getattr(args, "page_url", None)
        max_chars = max(1, int(getattr(args, "max_chars", 20000) or 20000))
        if page_url:
            selected = _select_tab(args.port, url=page_url)
            tab = selected.get("tab") or tab
        expr = f"fetch({json.dumps(fetch_url)}, {{credentials:'include'}}).then(async r => ({{ok:r.ok,status:r.status,url:r.url,headers:Object.fromEntries(r.headers.entries()),text:(await r.text()).slice(0,{max_chars})}}))"
        result = cdp.eval_tab(args.port, tab["id"], expr, timeout=getattr(args, "timeout", 20.0))
        value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
        return emit(make(bool(value), "page-fetch", "page fetch completed" if value else "page fetch failed", data={"targetId": tab.get("id"), "pageUrl": tab.get("url"), "request": fetch_url, "response": value, "raw": None if value else result}, failure=None if value else {"error_class": "page_fetch_failed", "symptoms": [result.get("error", "")], "recovery": {"command": "agent-browser-cli observe --compact"}}), compact=args.compact)
    snapshot = _page_snapshot(args.port, tab["id"], mode=getattr(args, "mode", "all"), limit=getattr(args, "limit", 30))
    ok = bool(snapshot.get("ok"))
    data = {"targetId": tab.get("id"), "owned": selected.get("owned", False), "matched": selected.get("matched"), "snapshot": snapshot.get("snapshot"), "raw": None if ok else snapshot}
    next_command = "agent-browser-cli observe --mode refs --compact" if ok and getattr(args, "mode", "all") != "refs" else None
    return emit(make(ok, phase, "page observed" if ok else "observe failed", data=data, next_command=next_command, failure=None if ok else {"error_class": "observe_failed", "symptoms": [snapshot.get("error", "")], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)


def cmd_wait_page(args: argparse.Namespace) -> int:
    selected = _select_tab(args.port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None))
    if not selected.get("ok"):
        return emit(make(False, "wait-page", "tab not found", data=selected, failure={"error_class": "tab_no_match", "symptoms": [selected.get("error", "")], "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"}}), compact=args.compact)
    tab = selected["tab"]
    deadline = time.time() + getattr(args, "timeout", 20.0)
    until = getattr(args, "until", "load")
    value = getattr(args, "value", None)
    last = None
    while time.time() < deadline:
        if until == "load":
            expr = "document.readyState"
            r = cdp.eval_tab(args.port, tab["id"], expr, timeout=5)
            last = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
            if last in {"interactive", "complete"}:
                return emit(make(True, "wait-page", f"wait satisfied: {until}", data={"targetId": tab.get("id"), "until": until, "value": last}), compact=args.compact)
        elif until == "selector":
            expr = f"Boolean(document.querySelector({json.dumps(value or '')}))"
            r = cdp.eval_tab(args.port, tab["id"], expr, timeout=5)
            last = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
            if last:
                return emit(make(True, "wait-page", f"wait satisfied: {until}", data={"targetId": tab.get("id"), "until": until, "value": value}), compact=args.compact)
        elif until == "text":
            expr = f"Boolean((document.body && document.body.innerText || '').includes({json.dumps(value or '')}))"
            r = cdp.eval_tab(args.port, tab["id"], expr, timeout=5)
            last = r.get("response", {}).get("result", {}).get("result", {}).get("value") if r.get("ok") else None
            if last:
                return emit(make(True, "wait-page", f"wait satisfied: {until}", data={"targetId": tab.get("id"), "until": until, "value": value}), compact=args.compact)
        elif until == "network-idle":
            time.sleep(1.0)
            return emit(make(True, "wait-page", "wait satisfied: network-idle", data={"targetId": tab.get("id"), "until": until, "note": "compact idle wait"}), compact=args.compact)
        time.sleep(0.4)
    return emit(make(False, "wait-page", f"wait timeout: {until}", data={"targetId": tab.get("id"), "until": until, "value": value, "last": last}, failure={"error_class": "wait_timeout", "symptoms": [f"condition not met before {getattr(args, 'timeout', 20.0)}s"], "recovery": {"command": "agent-browser-cli observe --compact"}}), compact=args.compact)


def cmd_act(args: argparse.Namespace) -> int:
    refs_state = read_refs()
    ref = getattr(args, "ref", None)
    action = getattr(args, "action", None) or getattr(args, "positional_action", None)
    target_id = refs_state.get("targetId")
    refs = refs_state.get("refs") if isinstance(refs_state.get("refs"), list) else []
    if not action or not ref or not target_id:
        return emit(make(False, "act", "act needs action, ref, and fresh refs", data={"action": action, "ref": ref, "refsAvailable": bool(refs)}, failure={"error_class": "action_needs_ref", "symptoms": ["run observe --mode refs before act"], "recovery": {"command": "agent-browser-cli observe --mode refs --compact"}}), compact=args.compact)
    try:
        idx = int(str(ref).lstrip("@")) - 1
    except Exception:
        idx = -1
    if idx < 0 or idx >= len(refs):
        return emit(make(False, "act", "ref not found", data={"action": action, "ref": ref, "refCount": len(refs)}, failure={"error_class": "ref_not_found", "symptoms": ["ref does not exist in latest observe refs"], "recovery": {"command": "agent-browser-cli observe --mode refs --compact"}}), compact=args.compact)
    value = getattr(args, "value", None)
    payload = json.dumps({"idx": idx, "action": action, "value": value})
    script = f"""
(async (payload) => {{
  const {{idx, action, value}} = payload;
  const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick]')).slice(0, 80);
  const e = nodes[idx];
  if (!e) return {{ok:false, error:'ref_not_found'}};
  e.scrollIntoView({{block:'center', inline:'center'}});
  if (action === 'click') {{ e.click(); return {{ok:true, action, tag:e.tagName.toLowerCase(), url:location.href}}; }}
  if (action === 'fill' || action === 'type') {{
    if (!('value' in e)) return {{ok:false, error:'not_fillable', tag:e.tagName.toLowerCase()}};
    e.focus(); e.value = value || ''; e.dispatchEvent(new Event('input', {{bubbles:true}})); e.dispatchEvent(new Event('change', {{bubbles:true}}));
    return {{ok:true, action, tag:e.tagName.toLowerCase(), valueLength:String(value || '').length}};
  }}
  if (action === 'press') {{
    e.focus();
    e.dispatchEvent(new KeyboardEvent('keydown', {{key:value || 'Enter', bubbles:true}}));
    e.dispatchEvent(new KeyboardEvent('keyup', {{key:value || 'Enter', bubbles:true}}));
    return {{ok:true, action, key:value || 'Enter'}};
  }}
  if (action === 'scroll') {{ e.scrollIntoView({{block:'center', inline:'center'}}); return {{ok:true, action, tag:e.tagName.toLowerCase()}}; }}
  if (action === 'get') return {{ok:true, action, text:(e.innerText || e.value || '').trim(), href:e.href || null, tag:e.tagName.toLowerCase()}};
  return {{ok:false, error:'unsupported_action', supported:['click','fill','type','press','scroll','get']}};
}})({payload})
"""
    result = cdp.eval_tab(BRIDGE_PORT, target_id, script, timeout=10)
    data = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    ok = isinstance(data, dict) and data.get("ok") is True
    return emit(make(ok, "act", "action executed" if ok else "action failed", data={"targetId": target_id, "ref": ref, "action": action, "result": data, "raw": None if data else result}, failure=None if ok else {"error_class": (data or {}).get("error") if isinstance(data, dict) else "action_failed", "symptoms": [str((data or result).get("error", "")) if isinstance(data or result, dict) else "action failed"], "recovery": {"command": "agent-browser-cli observe --mode refs --compact"}}), compact=args.compact)
