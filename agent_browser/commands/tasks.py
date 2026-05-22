from __future__ import annotations

import argparse
import json
from pathlib import Path

from agent_browser import bridge, cdp
from agent_browser.config import BRIDGE_PORT, CHROME_PORT, LIVE_PORT
from agent_browser.cookies import live_cookie_rows, read_user_cookie_rows, rows_to_cdp_cookies, write_cdp_cookies
from agent_browser.downloads import browser_download, default_output
from agent_browser.envelope import emit, make
from agent_browser.uploads import set_file_input_files
from agent_browser.commands.page import extract_from_snapshot, page_snapshot, select_tab, wait_ready


def cmd_cookie_sync(args: argparse.Namespace) -> int:
    source = "sqlite"; attempts: list[dict[str, object]] = []
    if args.source == "auto":
        live_rows = live_cookie_rows(args.domain, port=args.live_port, limit=args.limit)
        attempts.append({"sourceMode": "live", "ok": bool(live_rows.get("ok")), "count": int(live_rows.get("count") or 0), "error": live_rows.get("error")})
        if live_rows.get("ok") and live_rows.get("count"):
            rows = live_rows; source = "live"
        else:
            rows = read_user_cookie_rows(args.domain, limit=args.limit, include_values=bool(args.execute), all_profiles=bool(getattr(args, "all_profiles", False))); source = "sqlite-fallback"
            attempts.append({"sourceMode": "sqlite", "ok": bool(rows.get("ok")), "count": int(rows.get("count") or 0), "error": rows.get("error")})
    else:
        rows = live_cookie_rows(args.domain, port=args.live_port, limit=args.limit) if args.source == "live" else read_user_cookie_rows(args.domain, limit=args.limit, include_values=bool(args.execute), all_profiles=bool(getattr(args, "all_profiles", False)))
        source = args.source
    if not rows.get("ok"):
        return emit(make(False, "cookie-sync", "cookie source unavailable", data=rows, failure={"error_class": "auth_state_missing", "symptoms": [rows.get("error", "")], "recovery": None}), compact=args.compact)
    summary = {k: v for k, v in rows.items() if k != "cookies"}; summary["cookie_names"] = [c["name"] for c in rows.get("cookies", [])[:50]]; summary["execute"] = bool(args.execute); summary["sourceMode"] = source; summary["sourceAttempts"] = attempts
    if not args.execute:
        summary["note"] = "dry-run only; run --execute to write via CDP"; summary["ready"] = rows.get("count", 0) > 0; summary["authState"] = "available" if summary["ready"] else "missing"; all_flag = " --all" if getattr(args, "all_profiles", False) else ""
        next_command = f"agent-browser-cli cookie-sync --domain {args.domain or '<domain>'}{all_flag} --execute --compact" if rows.get("count", 0) > 0 else None
        failure = None if rows.get("count", 0) > 0 else {"error_class": "auth_state_missing", "symptoms": ["no cookies found for requested domain"], "recovery": {"command": "agent-browser-cli open-and-scan https://<domain> --compact"}}
        return emit(make(True, "cookie-sync", "cookie sync dry-run ready" if rows.get("count", 0) > 0 else "cookie sync dry-run found no cookies", data=summary, next_command=next_command, failure=failure, decision="continue" if rows.get("count", 0) > 0 else "recover"), compact=args.compact)
    bridge_state = bridge.ensure_bridge(BRIDGE_PORT, chrome_port=CHROME_PORT); summary["bridgeReady"] = bool(bridge_state.get("ok"))
    if not bridge_state.get("ok") or not bridge_state.get("ws_endpoint"):
        return emit(make(False, "cookie-sync", "managed bridge unavailable", data=summary, failure={"error_class": "bridge_not_ready", "symptoms": ["CDP bridge is not reachable"], "recovery": {"command": "agent-browser-cli bridge-up --compact"}}), compact=args.compact)
    decryptable = rows_to_cdp_cookies(rows.get("cookies", []), limit=min(args.limit, 300)); summary["decryptable_count"] = len(decryptable)
    if not decryptable:
        return emit(make(False, "cookie-sync", "no decryptable cookies to write", data=summary, failure={"error_class": "cookie_decrypt_unavailable", "symptoms": ["Chrome cookie values are unavailable, likely app-bound encrypted or locked source profile"], "recovery": {"command": "agent-browser-cli cookie-sync --domain <domain> --all --dry-run --compact"}}), compact=args.compact)
    write = write_cdp_cookies(decryptable, ws_url=bridge_state["ws_endpoint"], timeout=20); summary["write"] = {k: v for k, v in write.items() if k != "response"}
    verify = cdp.node_cdp_call(bridge_state["ws_endpoint"], "Storage.getCookies", {}, timeout=20); cookies = verify.get("response", {}).get("result", {}).get("cookies", []) if verify.get("ok") else []; domain = (args.domain or "").lstrip(".")
    expected = {(c.get("domain"), c.get("name"), c.get("path"), c.get("value")) for c in decryptable}; actual = {(c.get("domain"), c.get("name"), c.get("path"), c.get("value")) for c in cookies if not domain or domain in (c.get("domain") or "")}; matched = len(expected & actual); verify_ok = bool(verify.get("ok")) and matched == len(expected) and bool(expected)
    summary["verify"] = {"ok": verify_ok, "domain": args.domain, "domain_cookie_count": len(actual), "expected_count": len(expected), "matched_count": matched, "valueMatch": verify_ok}; ok = bool(write.get("ok")) and verify_ok
    return emit(make(ok, "cookie-sync", "cookie sync executed" if ok else "cookie sync verification failed", data=summary, failure=None if ok else {"error_class": "cookie_verify_failed" if write.get("ok") else "cookie_write_failed", "symptoms": [write.get("error", "") or "written cookies did not match Storage.getCookies verification"], "recovery": {"command": "agent-browser-cli cookie-sync --domain <domain> --source sqlite --execute --compact"}}), compact=args.compact)


def cmd_download(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser() if args.output else default_output(args.filename)
    result = browser_download(args.url, output, port=args.port, timeout=args.timeout, allow_direct=bool(getattr(args, "allow_direct", False)))
    phase = getattr(args, "phase", "download")
    return emit(make(bool(result.get("ok")), phase, "download landed" if result.get("ok") else "download failed", data=result, artifacts=[{"path": result.get("path"), "sha256": result.get("sha256"), "size": result.get("size")}] if result.get("ok") else [], failure=None if result.get("ok") else {"error_class": result.get("error") or "download_not_landed", "symptoms": [result.get("error", "")], "recovery": {"command": result.get("recovery")} if result.get("recovery") else None}), compact=args.compact)


def cmd_task(args: argparse.Namespace) -> int:
    if args.task_command == "download": args.output = str(Path(args.out_dir).expanduser() / args.filename) if args.out_dir and args.filename else args.output; args.phase = "task.download"; return cmd_download(args)
    if args.task_command == "upload":
        selected = select_tab(args.port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None), open_new=bool(getattr(args, "open_new", False)))
        if not selected.get("ok"): return emit(make(False, "task.upload", "tab not found", data=selected, failure={"error_class": "tab_no_match", "symptoms": [selected.get("error", "")], "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"}}), compact=args.compact)
        tab = selected["tab"]
        if getattr(args, "url", None): wait_ready(args.port, tab["id"], timeout=min(float(getattr(args, "timeout", 10.0)), 20.0), expected_url=getattr(args, "url", None))
        result = set_file_input_files(args.port, tab["id"], list(getattr(args, "files", []) or []), selector=getattr(args, "selector", "input[type=file]"), timeout=float(getattr(args, "timeout", 15.0))); ok = bool(result.get("ok"))
        return emit(make(ok, "task.upload", "upload files attached" if ok else "upload failed", data={"targetId": tab.get("id"), "url": tab.get("url"), **result}, failure=None if ok else {"error_class": result.get("error") or "upload_failed", "symptoms": [str(result.get("error") or "upload failed")], "recovery": {"command": "agent-browser-cli observe --mode refs --compact"}}), compact=args.compact)
    if args.task_command == "open-observe": args.mode = getattr(args, "mode", "all"); args.open_new = True; from agent_browser.commands.interaction import cmd_observe; return cmd_observe(args)
    if args.task_command == "extract":
        selected = select_tab(args.port, url=getattr(args, "url", None), open_new=False)
        if not selected.get("ok"): return emit(make(False, "task.extract", "tab not found", data=selected, failure={"error_class": "tab_no_match", "symptoms": [selected.get("error", "")], "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"}}), compact=args.compact)
        tab = selected["tab"]
        if getattr(args, "url", None):
            ready = wait_ready(args.port, tab["id"], timeout=min(float(getattr(args, "timeout", 10.0)), 20.0), expected_url=getattr(args, "url", None))
            if not ready.get("ok"): return emit(make(False, "task.extract", "page not ready", data={"targetId": tab.get("id"), "url": tab.get("url"), "ready": ready}, failure={"error_class": "page_not_ready", "symptoms": [str(ready.get("state") or ready.get("error") or "expected url not ready")], "recovery": {"command": "agent-browser-cli open-and-scan <url> --compact"}}), compact=args.compact)
        mode = getattr(args, "mode", "text"); snap = page_snapshot(args.port, tab["id"], mode="article" if mode == "article" else "all", limit=getattr(args, "limit", 30))
        if not snap.get("ok"): return emit(make(False, "task.extract", "snapshot failed", data=snap, failure={"error_class": "snapshot_failed", "symptoms": [snap.get("error", "")], "recovery": {"command": "agent-browser-cli observe --compact"}}), compact=args.compact)
        extracted = extract_from_snapshot(snap["snapshot"], mode); artifacts = list(snap.get("artifacts") or []); out_dir = getattr(args, "out_dir", None)
        if out_dir:
            root = Path(out_dir).expanduser(); root.mkdir(parents=True, exist_ok=True); path = root / f"extract-{mode}.json"; path.write_text(json.dumps(extracted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"); artifacts.append({"path": str(path)})
        return emit(make(True, "task.extract", f"extract mode={mode}", data={"url": tab.get("url"), "mode": mode, "goal": getattr(args, "goal", None), "result": extracted}, artifacts=artifacts), compact=args.compact)
    raise RuntimeError(args.task_command)
