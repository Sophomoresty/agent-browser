from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
from pathlib import Path

from agent_browser import bridge, cdp
from agent_browser import live as live_bridge
from agent_browser.commands.page import extract_from_snapshot, page_snapshot, select_tab, wait_ready
from agent_browser.config import (
    BRIDGE_PORT,
    CHROME_PORT,
    HOME,
    IS_DARWIN,
    LIVE_PORT,
    PACKAGE_EXTENSION_DIR,
    WINDOWS_HOME,
)
from agent_browser.cookies import live_cookie_rows, read_user_cookie_rows, rows_to_cdp_cookies, write_cdp_cookies
from agent_browser.downloads import browser_download, default_output
from agent_browser.envelope import emit, make
from agent_browser.uploads import set_file_input_files

IGNORED_AUTH_COOKIE_NAMES = {
    "__stripe_mid",
    "__stripe_sid",
    "_ga",
    "_ga_*",
    "_gid",
    "_gcl_au",
    "_cfuvid",
    "cf_clearance",
    "g_state",
}


def _cookie_name(row: dict[str, object]) -> str:
    return str(row.get("name") or "")


def _is_ignored_auth_cookie(row: dict[str, object]) -> bool:
    name = _cookie_name(row)
    if name in IGNORED_AUTH_COOKIE_NAMES:
        return True
    return name.startswith("_ga_") or name.startswith("__stripe_")


def _auth_candidate_count(rows: dict[str, object]) -> int:
    cookies = rows.get("cookies")
    if not isinstance(cookies, list):
        return 0
    return sum(1 for row in cookies if isinstance(row, dict) and not _is_ignored_auth_cookie(row))


def _auth_candidate_rows(rows: dict[str, object]) -> list[dict[str, object]]:
    cookies = rows.get("cookies")
    if not isinstance(cookies, list):
        return []
    return [row for row in cookies if isinstance(row, dict) and not _is_ignored_auth_cookie(row)]


def _syncable_cookie_rows(rows: dict[str, object]) -> list[dict[str, object]]:
    cookies = rows.get("cookies")
    if not isinstance(cookies, list):
        return []
    return [row for row in cookies if isinstance(row, dict)]


def _cookie_source_locked(rows: dict[str, object]) -> bool:
    if bool(rows.get("sqliteLocked")):
        return True
    for item in rows.get("checked") or []:
        if not isinstance(item, dict) or item.get("ok"):
            continue
        error = str(item.get("error") or "").lower()
        if (
            "permission denied" in error
            or "being used by another process" in error
            or "unable to open database" in error
        ):
            return True
    return False


def _missing_cookie_failure(
    rows: dict[str, object], args: argparse.Namespace, *, ready: bool
) -> dict[str, object] | None:
    if ready:
        return None
    all_flag = " --all" if getattr(args, "all_profiles", False) else ""
    domain = args.domain or "<domain>"
    safe_domain = shlex.quote(domain)
    safe_url = shlex.quote(f"https://{domain}")
    sqlite_locked = _cookie_source_locked(rows)
    if int(rows.get("count") or 0) > 0:
        recovery: dict[str, object] = {
            "command": f"agent-browser-cli cookie-sync --domain {safe_domain}{all_flag} --source live --dry-run "
        }
        if sqlite_locked:
            recovery["sqlite_fallback"] = (
                f"agent-browser-cli cookie-sync --domain {safe_domain}{all_flag} --source sqlite --execute "
            )
            recovery["sqlite_fallback_requires"] = [
                "fully exit user Chrome only if live extension cannot see the target site's auth cookies"
            ]
        return {
            "error_class": "cookie_source_empty",
            "symptoms": ["live extension and sqlite fallback found no cookies for requested domain"],
            "recovery": recovery,
        }
    if sqlite_locked:
        return {
            "error_class": "cookie_source_locked",
            "symptoms": ["sqlite cookie database is locked and live extension found no cookies for requested domain"],
            "recovery": {
                "command": f"agent-browser-cli cookie-sync --domain {safe_domain} --source live --dry-run ",
                "requires": [
                    "keep the target site open in user Chrome with Agent Browser Bridge extension enabled; do not close Chrome by default"
                ],
                "fallback_command": f"agent-browser-cli cookie-sync --domain {safe_domain}{all_flag} --source sqlite --execute ",
                "fallback_requires": [
                    "fully exit user Chrome only if live extension cannot see the target site's auth cookies"
                ],
            },
        }
    return {
        "error_class": "auth_state_missing",
        "symptoms": ["live extension found no cookies for requested domain; this is not a sqlite lock"],
        "recovery": {
            "command": f"agent-browser-cli live cookies --domain {safe_domain} ",
            "requires": [
                "target account must finish login in user Chrome; if the site uses bearer tokens instead of cookies, capture API traffic with jsh"
            ],
            "fallback_command": f"agent-browser-cli go {safe_url} ",
        },
    }


def _darwin_cookie_sync_sqlite_disabled() -> dict:
    return {
        "error_class": "cookie_sync_darwin_live_required",
        "symptoms": [
            "Darwin cannot decrypt the user's Chrome sqlite cookies",
            "cookie-setup into main Chrome is disabled unless AGENT_BROWSER_COOKIE_SETUP_MAIN=1"],
        "recovery": {
            "command": "agent-browser-cli look --label son ",
            "requires": [
                "son/union live-bridge only if the user already loaded the bridge extension; do not run cookie-setup by default"],
        },
    }


def cmd_cookie_sync(args: argparse.Namespace) -> int:
    # Ensure the live bridge is running so the extension-based cookie path works.
    # Idempotent; returns immediately if already listening.
    live_bridge.start_live_bridge(args.live_port)

    if IS_DARWIN and args.source == "sqlite":
        failure = _darwin_cookie_sync_sqlite_disabled()
        return emit(
            make(
                False,
                "cookie-sync",
                "Darwin cookie-sync sqlite path is unavailable",
                data={"sourceMode": "sqlite", "error_class": failure["error_class"]},
                failure=failure,
            ),
            compact=args.compact,
        )

    source = "sqlite"
    attempts: list[dict[str, object]] = []
    if args.source == "auto":
        live_rows = live_cookie_rows(
            args.domain, port=args.live_port, limit=args.limit, include_values=bool(args.execute)
        )
        live_sync_count = int(live_rows.get("count") or 0)
        live_auth_candidates = _auth_candidate_count(live_rows)
        attempts.append(
            {
                "sourceMode": "live",
                "ok": bool(live_rows.get("ok")),
                "count": live_sync_count,
                "cookieCount": live_sync_count,
                "authCandidateCount": live_auth_candidates,
                "error": live_rows.get("error"),
                "attempts": live_rows.get("attempts"),
            }
        )
        if live_rows.get("ok") and live_sync_count:
            rows = live_rows
            source = "live"
        elif IS_DARWIN:
            failure = _darwin_cookie_sync_sqlite_disabled()
            return emit(
                make(
                    False,
                    "cookie-sync",
                    "Darwin cookie-sync needs live-bridge cookies; sqlite decrypt is unavailable",
                    data={
                        "sourceMode": "live",
                        "sourceAttempts": attempts,
                        "error_class": failure["error_class"],
                    },
                    failure=failure,
                ),
                compact=args.compact,
            )
        else:
            sqlite_rows = read_user_cookie_rows(
                args.domain,
                limit=args.limit,
                include_values=bool(args.execute),
                all_profiles=bool(getattr(args, "all_profiles", False)),
            )
            attempts.append(
                {
                    "sourceMode": "sqlite",
                    "ok": bool(sqlite_rows.get("ok")),
                    "count": int(sqlite_rows.get("count") or 0),
                    "cookieCount": int(sqlite_rows.get("count") or 0),
                    "authCandidateCount": _auth_candidate_count(sqlite_rows),
                    "error": sqlite_rows.get("error"),
                    "locked": _cookie_source_locked(sqlite_rows),
                }
            )
            if sqlite_rows.get("ok") and int(sqlite_rows.get("count") or 0):
                rows = sqlite_rows
                source = "sqlite-fallback"
            else:
                rows = live_rows if live_rows.get("ok") else sqlite_rows
                source = "live" if live_rows.get("ok") else "sqlite-fallback"
                if isinstance(rows, dict) and sqlite_rows.get("checked"):
                    rows = {
                        **rows,
                        "sqliteChecked": sqlite_rows.get("checked"),
                        "sqliteLocked": _cookie_source_locked(sqlite_rows),
                    }
    else:
        rows = (
            live_cookie_rows(args.domain, port=args.live_port, limit=args.limit, include_values=bool(args.execute))
            if args.source == "live"
            else read_user_cookie_rows(
                args.domain,
                limit=args.limit,
                include_values=bool(args.execute),
                all_profiles=bool(getattr(args, "all_profiles", False)),
            )
        )
        source = args.source
    if not rows.get("ok"):
        return emit(
            make(
                False,
                "cookie-sync",
                "cookie source unavailable",
                data=rows,
                failure={"error_class": "auth_state_missing", "symptoms": [rows.get("error", "")], "recovery": None},
            ),
            compact=args.compact,
        )
    sync_rows = _syncable_cookie_rows(rows)
    auth_candidate_rows = _auth_candidate_rows(rows)
    auth_candidate_count = len(auth_candidate_rows)
    summary = {k: v for k, v in rows.items() if k != "cookies"}
    summary["cookie_names"] = [c["name"] for c in sync_rows[:50]]
    summary["auth_cookie_names"] = [c["name"] for c in auth_candidate_rows[:50]]
    summary["syncCookieCount"] = len(sync_rows)
    summary["authCandidateCount"] = auth_candidate_count
    summary["execute"] = bool(args.execute)
    summary["sourceMode"] = source
    summary["sourceAttempts"] = attempts
    summary["syncReady"] = bool(sync_rows)
    summary["authReady"] = bool(auth_candidate_count)
    summary["ready"] = bool(sync_rows)
    summary["authState"] = (
        "available" if summary["authReady"] else ("third_party_only" if summary["syncReady"] else "missing")
    )
    summary["diagnostics"] = {
        "authState": summary["authState"],
        "authReady": summary["authReady"],
        "syncReady": summary["syncReady"],
    }
    if not args.execute:
        summary["note"] = "dry-run only; run --execute to write syncable cookies via CDP"
        all_flag = " --all" if getattr(args, "all_profiles", False) else ""
        next_command = (
            f"agent-browser-cli cookie-sync --domain {args.domain or '<domain>'}{all_flag} --execute "
            if summary["ready"]
            else None
        )
        failure = None if summary["ready"] else _missing_cookie_failure(rows, args, ready=False)
        ok = bool(summary["ready"])
        return emit(
            make(
                ok,
                "cookie-sync",
                "cookie sync dry-run ready" if summary["ready"] else "cookie sync dry-run found no cookies",
                data=summary,
                next_command=next_command,
                failure=failure,
                decision="continue" if summary["ready"] else "recover",
            ),
            compact=args.compact,
        )
    if not sync_rows:
        failure = _missing_cookie_failure(rows, args, ready=False)
        error_class = (failure or {}).get("error_class") or "cookie_source_empty"
        return emit(
            make(
                False,
                "cookie-sync",
                "no cookies available; execute skipped",
                data=summary,
                failure=failure
                or {
                    "error_class": error_class,
                    "symptoms": ["no cookies found"],
                    "recovery": {
                        "command": "agent-browser-cli cookie-sync --domain <domain> --all --dry-run "
                    },
                },
            ),
            compact=args.compact,
        )
    bridge_state = bridge.ensure_bridge(BRIDGE_PORT, chrome_port=CHROME_PORT)
    summary["bridgeReady"] = bool(bridge_state.get("ok"))
    if not bridge_state.get("ok") or not bridge_state.get("ws_endpoint"):
        return emit(
            make(
                False,
                "cookie-sync",
                "managed bridge unavailable",
                data=summary,
                failure={
                    "error_class": "bridge_not_ready",
                    "symptoms": ["CDP bridge is not reachable"],
                    "recovery": {"command": "agent-browser-cli bridge-up "},
                },
            ),
            compact=args.compact,
        )
    decryptable = rows_to_cdp_cookies(sync_rows, limit=min(args.limit, 300))
    summary["decryptable_count"] = len(decryptable)
    if not decryptable:
        return emit(
            make(
                False,
                "cookie-sync",
                "no decryptable cookies to write",
                data=summary,
                failure={
                    "error_class": "cookie_decrypt_unavailable",
                    "symptoms": [
                        "Chrome cookie values are unavailable, likely app-bound encrypted or locked source profile"
                    ],
                    "recovery": {
                        "command": "agent-browser-cli cookie-sync --domain <domain> --all --dry-run "
                    },
                },
            ),
            compact=args.compact,
        )
    write = write_cdp_cookies(decryptable, ws_url=bridge_state["ws_endpoint"], timeout=20)
    summary["write"] = {k: v for k, v in write.items() if k != "response"}
    verify = cdp.node_cdp_call(bridge_state["ws_endpoint"], "Storage.getCookies", {}, timeout=20)
    cookies = verify.get("response", {}).get("result", {}).get("cookies", []) if verify.get("ok") else []
    domain = (args.domain or "").lstrip(".")
    expected = {(c.get("domain"), c.get("name"), c.get("path"), c.get("value")) for c in decryptable}
    actual = {
        (c.get("domain"), c.get("name"), c.get("path"), c.get("value"))
        for c in cookies
        if not domain or domain in (c.get("domain") or "")
    }
    matched = len(expected & actual)
    verify_ok = bool(verify.get("ok")) and matched == len(expected) and bool(expected)
    summary["verify"] = {
        "ok": verify_ok,
        "domain": args.domain,
        "domain_cookie_count": len(actual),
        "expected_count": len(expected),
        "matched_count": matched,
        "valueMatch": verify_ok,
    }
    ok = bool(write.get("ok")) and verify_ok
    return emit(
        make(
            ok,
            "cookie-sync",
            "cookie sync executed" if ok else "cookie sync verification failed",
            data=summary,
            failure=None
            if ok
            else {
                "error_class": "cookie_verify_failed" if write.get("ok") else "cookie_write_failed",
                "symptoms": [write.get("error", "") or "written cookies did not match Storage.getCookies verification"],
                "recovery": {
                    "command": "agent-browser-cli cookie-sync --domain <domain> --source sqlite --execute "
                },
            },
        ),
        compact=args.compact,
    )


def cmd_download(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser() if args.output else default_output(args.filename)
    result = browser_download(
        args.url, output, port=args.port, timeout=args.timeout, allow_direct=bool(getattr(args, "allow_direct", False))
    )
    phase = getattr(args, "phase", "download")
    return emit(
        make(
            bool(result.get("ok")),
            phase,
            "download landed" if result.get("ok") else "download failed",
            data=result,
            artifacts=[{"path": result.get("path"), "sha256": result.get("sha256"), "size": result.get("size")}]
            if result.get("ok")
            else [],
            failure=None
            if result.get("ok")
            else {
                "error_class": result.get("error") or "download_not_landed",
                "symptoms": [result.get("error", "")],
                "recovery": {"command": result.get("recovery")} if result.get("recovery") else None,
            },
        ),
        compact=args.compact,
    )


def cmd_task(args: argparse.Namespace) -> int:
    if args.task_command == "download":
        args.output = (
            str(Path(args.out_dir).expanduser() / args.filename) if args.out_dir and args.filename else args.output
        )
        args.phase = "task.download"
        return cmd_download(args)
    if args.task_command == "upload":
        selected = select_tab(
            args.port,
            url=getattr(args, "url", None),
            target_id=getattr(args, "target_id", None),
            open_new=bool(getattr(args, "open_new", False)),
        )
        if not selected.get("ok"):
            return emit(
                make(
                    False,
                    "task.upload",
                    "tab not found",
                    data=selected,
                    failure={
                        "error_class": "tab_no_match",
                        "symptoms": [selected.get("error", "")],
                        "recovery": {"command": "agent-browser-cli go <url> "},
                    },
                ),
                compact=args.compact,
            )
        tab = selected["tab"]
        if getattr(args, "url", None):
            wait_ready(
                args.port,
                tab["id"],
                timeout=min(float(getattr(args, "timeout", 10.0)), 20.0),
                expected_url=getattr(args, "url", None),
            )
        result = set_file_input_files(
            args.port,
            tab["id"],
            list(getattr(args, "files", []) or []),
            selector=getattr(args, "selector", "input[type=file]"),
            timeout=float(getattr(args, "timeout", 15.0)),
        )
        ok = bool(result.get("ok"))
        return emit(
            make(
                ok,
                "task.upload",
                "upload files attached" if ok else "upload failed",
                data={"targetId": tab.get("id"), "url": tab.get("url"), **result},
                failure=None
                if ok
                else {
                    "error_class": result.get("error") or "upload_failed",
                    "symptoms": [str(result.get("error") or "upload failed")],
                    "recovery": {"command": "agent-browser-cli look "},
                },
            ),
            compact=args.compact,
        )
    if args.task_command == "open-observe":
        args.mode = getattr(args, "mode", "all")
        args.open_new = True
        from agent_browser.commands.page import cmd_scan

        return cmd_scan(args)
    if args.task_command == "extract":
        selected = select_tab(args.port, url=getattr(args, "url", None), open_new=False)
        if not selected.get("ok"):
            return emit(
                make(
                    False,
                    "task.extract",
                    "tab not found",
                    data=selected,
                    failure={
                        "error_class": "tab_no_match",
                        "symptoms": [selected.get("error", "")],
                        "recovery": {"command": "agent-browser-cli go <url> "},
                    },
                ),
                compact=args.compact,
            )
        tab = selected["tab"]
        if getattr(args, "url", None):
            ready = wait_ready(
                args.port,
                tab["id"],
                timeout=min(float(getattr(args, "timeout", 10.0)), 20.0),
                expected_url=getattr(args, "url", None),
            )
            if not ready.get("ok"):
                return emit(
                    make(
                        False,
                        "task.extract",
                        "page not ready",
                        data={"targetId": tab.get("id"), "url": tab.get("url"), "ready": ready},
                        failure={
                            "error_class": "page_not_ready",
                            "symptoms": [str(ready.get("state") or ready.get("error") or "expected url not ready")],
                            "recovery": {"command": "agent-browser-cli go <url> "},
                        },
                    ),
                    compact=args.compact,
                )
        mode = getattr(args, "mode", "text")
        snap = page_snapshot(
            args.port, tab["id"], mode="article" if mode == "article" else "all", limit=getattr(args, "limit", 30)
        )
        if not snap.get("ok"):
            return emit(
                make(
                    False,
                    "task.extract",
                    "snapshot failed",
                    data=snap,
                    failure={
                        "error_class": "snapshot_failed",
                        "symptoms": [snap.get("error", "")],
                        "recovery": {"command": "agent-browser-cli look "},
                    },
                ),
                compact=args.compact,
            )
        extracted = extract_from_snapshot(snap["snapshot"], mode)
        artifacts = list(snap.get("artifacts") or [])
        out_dir = getattr(args, "out_dir", None)
        if out_dir:
            root = Path(out_dir).expanduser()
            root.mkdir(parents=True, exist_ok=True)
            path = root / f"extract-{mode}.json"
            path.write_text(json.dumps(extracted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            artifacts.append({"path": str(path)})
        return emit(
            make(
                True,
                "task.extract",
                f"extract mode={mode}",
                data={"url": tab.get("url"), "mode": mode, "goal": getattr(args, "goal", None), "result": extracted},
                artifacts=artifacts,
            ),
            compact=args.compact,
        )
    raise RuntimeError(args.task_command)


def _user_extension_dir() -> Path:
    """Stable path for the cookie-bridge extension that the user loads into
    their main Chrome. Lives outside the package so ab upgrades do not
    invalidate Chrome's extension id / pinned state."""
    if IS_DARWIN:
        return HOME / "Library/Application Support/agent-browser-cli/main-chrome-ext"
    return WINDOWS_HOME / "AppData" / "Local" / "agent-browser-cli" / "main-chrome-ext"


def _cookie_setup_main_allowed() -> bool:
    return os.environ.get("AGENT_BROWSER_COOKIE_SETUP_MAIN") == "1"


def cmd_cookie_setup(args: argparse.Namespace) -> int:
    """Deploy the cookie-bridge extension for the user's main Chrome.

    Darwin refuses this by default: installing into the user's Chrome is
    forbidden unless AGENT_BROWSER_COOKIE_SETUP_MAIN=1 is set explicitly.
    """
    if IS_DARWIN and not _cookie_setup_main_allowed():
        return emit(
            make(
                False,
                "cookie-setup",
                "cookie-setup into main Chrome is disabled on Darwin",
                data={
                    "error_class": "cookie_setup_main_chrome_disabled",
                    "override": "AGENT_BROWSER_COOKIE_SETUP_MAIN=1",
                },
                failure={
                    "error_class": "cookie_setup_main_chrome_disabled",
                    "symptoms": ["Darwin will not install the live-bridge extension into the user's main Chrome"],
                    "recovery": {"command": "AGENT_BROWSER_COOKIE_SETUP_MAIN=1 agent-browser-cli cookie-setup "},
                },
            ),
            compact=args.compact,
        )

    src = PACKAGE_EXTENSION_DIR
    if not src.is_dir():
        return emit(
            make(False, "cookie-setup", "extension source missing",
                 data={"source": str(src)},
                 failure={"error_class": "extension_source_missing",
                          "symptoms": [f"package extension dir not found: {src}"],
                          "recovery": None}),
            compact=args.compact,
        )

    dest = _user_extension_dir()
    deployed: list[str] = []
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for f in src.iterdir():
            if f.is_file():
                shutil.copy2(f, dest / f.name)
                deployed.append(f.name)
        label = getattr(args, "label", None)
        if label:
            (dest / "bridge_config.js").write_text(
                "self.AGENT_BROWSER_BRIDGE_CONFIG = {\n"
                f' "label": {json.dumps(label)},\n'
                ' "ws_url": "ws://127.0.0.1:28765",\n'
                ' "probe_url": "http://127.0.0.1:28765"\n'
                "};\n",
                encoding="utf-8",
            )
            if "bridge_config.js" not in deployed:
                deployed.append("bridge_config.js")
    except OSError as exc:
        return emit(
            make(False, "cookie-setup", "extension deploy failed",
                 data={"source": str(src), "dest": str(dest), "error": str(exc)},
                 failure={"error_class": "extension_deploy_failed",
                          "symptoms": [str(exc)], "recovery": None}),
            compact=args.compact,
        )

    bridge_status = live_bridge.start_live_bridge(LIVE_PORT)

    dest_display = str(dest)
    if not IS_DARWIN and hasattr(bridge, "_wsl_to_windows_path"):
        dest_display = bridge._wsl_to_windows_path(dest) or dest_display

    sessions = live_bridge.live_sessions(LIVE_PORT)
    session_count = len(sessions.get("sessions", [])) if sessions.get("ok") else 0

    instructions = [
        "1) Open chrome://extensions/ in your MAIN Chrome (not the managed one).",
        "2) Toggle 'Developer mode' on (top-right).",
        "3) Click 'Load unpacked' and choose:",
        f" {dest_display}",
        "4) Confirm 'Agent Browser Bridge' shows up enabled.",
        "5) Run: agent-browser-cli cookie-setup --status to verify the bridge sees your tabs."]
    return emit(
        make(
            True,
            "cookie-setup",
            "extension deployed; load it into your main Chrome",
            data={
                "extensionDir": str(dest),
                "extensionDirWindows": dest_display,
                "deployed": deployed,
                "label": getattr(args, "label", None),
                "liveBridge": bridge_status,
                "sessionCount": session_count,
                "instructions": instructions,
            },
            next_command="agent-browser-cli cookie-setup --status ",
        ),
        compact=args.compact,
    )


def cmd_cookie_setup_status(args: argparse.Namespace) -> int:
    """Quick health: extension deployed? live bridge listening? any
    extension sessions connected (i.e. user finished loading the extension)?"""
    if IS_DARWIN and not _cookie_setup_main_allowed():
        dest = _user_extension_dir()
        deployed = dest.is_dir() and (dest / "manifest.json").is_file()
        return emit(
            make(
                False,
                "cookie-setup-status",
                "cookie-setup into main Chrome is disabled on Darwin",
                data={
                    "error_class": "cookie_setup_main_chrome_disabled",
                    "extensionDeployed": deployed,
                    "extensionDir": str(dest),
                    "override": "AGENT_BROWSER_COOKIE_SETUP_MAIN=1",
                },
                failure={
                    "error_class": "cookie_setup_main_chrome_disabled",
                    "symptoms": ["Darwin will not install the live-bridge extension into the user's main Chrome"],
                    "recovery": {"command": "AGENT_BROWSER_COOKIE_SETUP_MAIN=1 agent-browser-cli cookie-setup "},
                },
            ),
            compact=args.compact,
        )
    dest = _user_extension_dir()
    deployed = dest.is_dir() and (dest / "manifest.json").is_file()
    live_status = live_bridge.live_status(LIVE_PORT)
    sessions = live_bridge.live_sessions(LIVE_PORT)
    session_list = sessions.get("sessions", []) if sessions.get("ok") else []
    main_chrome_connected = any(
        not str(s.get("url") or "").startswith("chrome-extension://")
        for s in session_list
    ) and len(session_list) > 0
    next_step = None
    if not deployed:
        next_step = "agent-browser-cli cookie-setup "
    elif not main_chrome_connected:
        next_step = "agent-browser-cli cookie-setup # then load extension"
    return emit(
        make(
            bool(deployed and live_status.get("ok") and main_chrome_connected),
            "cookie-setup-status",
            "ready" if (deployed and live_status.get("ok") and main_chrome_connected)
            else ("extension not loaded yet" if deployed else "extension not deployed yet"),
            data={
                "extensionDeployed": deployed,
                "extensionDir": str(dest),
                "liveBridge": live_status,
                "sessionCount": len(session_list),
                "sessions": session_list,
                "mainChromeConnected": main_chrome_connected,
            },
            next_command=next_step,
        ),
        compact=args.compact,
    )
