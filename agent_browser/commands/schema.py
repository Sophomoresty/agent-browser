from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path

from agent_browser import bridge, cdp
from agent_browser.config import (
    ARTIFACT_DIR,
    BRIDGE_PORT,
    CHROME_PORT,
    EXTENSION_DIR,
    MAX_OWNED_TABS,
    SESSION_ID,
    STATE_DIR,
    VERSION,
)
from agent_browser.envelope import emit, make
from agent_browser.state import state_database_info


def cmd_schema_list() -> list[str]:
    return [
        "doctor",
        "schema",
        "self-test",
        "bridge-up",
        "bridge-health",
        "chrome-show",
        "chrome-hide",
        "live start",
        "live sessions",
        "live cookies",
        "list-tabs",
        "open-new-tab",
        "close-tab",
        "browser-cdp-command",
        "target current",
        "target adopt",
        "task download",
        "go",
        "look",
        "do",
        "eval",
        "fetch",
        "wait",
        "screenshot",
        "instance-up",
        "instance-down",
        "instance-list",
        "instance-gc",
        "session current",
        "session destroy",
        "proxy set",
        "proxy get"]


def cmd_schema(args: argparse.Namespace) -> int:
    aliases = {
        "list-tabs": ["tabs"],
        "open-new-tab": ["new-tab"],
    }
    data = {
        "commands": cmd_schema_list(),
        "aliases": aliases,
        "schema": "ab.envelope.v1",
        "version": VERSION,
        "sessionId": SESSION_ID,
        "mcpRuntimeUsed": False,
        "legacyRuntime": "removed",
        "removedCommands": ["page-fetch", "snapshot", "execute-js", "start", "_serve"],
        "retiredPolicy": "old aliases return legacy_command_removed with recovery; native commands stay authoritative",
        "maxOwnedTabs": MAX_OWNED_TABS,
        "targetLifecycle": {
            "leaseApi": ["target current", "target adopt"],
            "state": "SQLite WAL",
            "primary": "one stable tab per session; normal go navigates it",
            "secondary": "created only by --new-tab; idle TTL applies",
            "crossSessionFallback": False,
            "legacyTabs": "preserved unowned until explicit target adopt",
        },
    }
    return emit(make(True, "schema", "agent-browser command schema", data=data), compact=args.compact)


def cmd_doctor(args: argparse.Namespace) -> int:
    ext = bridge._windows_extension_dir()
    devtools = bool(cdp.version(BRIDGE_PORT))
    launch = (
        bridge.chrome_launch_diagnostics(CHROME_PORT) if devtools else {"ok": False, "error": "devtools unreachable"}
    )
    launch_ready = bool(launch.get("agentReady", launch.get("ok"))) if devtools else False
    database = state_database_info()
    data = {
        "version": VERSION,
        "sessionId": SESSION_ID,
        "stateDir": str(STATE_DIR),
        "artifactDir": str(ARTIFACT_DIR),
        "bridgePort": BRIDGE_PORT,
        "chromePort": CHROME_PORT,
        "devtoolsReachable": devtools,
        "launchAgentReady": launch_ready,
        "tabCount": len(cdp.tabs(BRIDGE_PORT)),
        "managedExtension": ext,
        "launch": launch,
        "maxOwnedTabs": MAX_OWNED_TABS,
        "stateDatabase": database,
    }
    ok = devtools and bool(ext.get("ok")) and launch_ready and database.get("integrity") == "ok"
    recovery = (
        "agent-browser-cli bridge-up --force-restart "
        if devtools and launch.get("ok") and not launch_ready
        else "agent-browser-cli bridge-up "
    )
    error_class = (
        "stale_launch_flags"
        if devtools and launch.get("ok") and not launch_ready
        else ("bridge_not_ready" if not devtools else "extension_not_loadable")
    )
    symptoms = (
        launch.get("missingAgentFlags")
        if error_class == "stale_launch_flags"
        else ["devtools unreachable" if not devtools else str(ext.get("error") or "extension unavailable")]
    )
    failure = None if ok else {"error_class": error_class, "symptoms": symptoms, "recovery": {"command": recovery}}
    return emit(
        make(
            ok,
            "doctor",
            "doctor ready" if ok else "doctor found gaps",
            data=data,
            next_command=None if ok else recovery,
            failure=failure,
        ),
        compact=args.compact,
    )


def cmd_self_test(args: argparse.Namespace) -> int:
    database = state_database_info()
    source_pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        installed_version = package_version("agent-browser-cli")
    except PackageNotFoundError:
        installed_version = None
    auto_recover_source = (Path(__file__).resolve().parents[1] / "auto_recover.py").read_text(
        encoding="utf-8", errors="replace"
    )
    checks = [
        {"name": "state_dir_parent", "ok": STATE_DIR.parent.exists()},
        {"name": "package_facade", "ok": Path(__file__).exists()},
        {
            "name": "package_metadata",
            "ok": source_pyproject.exists() or installed_version == VERSION,
            "detail": {"sourceTree": source_pyproject.exists(), "installedVersion": installed_version},
        },
        {
            "name": "extension_source_canonical",
            "ok": EXTENSION_DIR.exists() and (EXTENSION_DIR / "manifest.json").exists(),
        },
        {
            "name": "sqlite_wal_integrity",
            "ok": database.get("integrity") == "ok" and database.get("journalMode") == "wal",
            "detail": database,
        },
        {"name": "non_default_session_identity", "ok": bool(SESSION_ID) and SESSION_ID != "default", "sessionId": SESSION_ID},
        {
            "name": "no_cross_session_page_fallback",
            "ok": "fallback_page" not in auto_recover_source and "pages[0]" not in auto_recover_source,
        },
        {
            "name": "target_verify_registered",
            "ok": all(command in cmd_schema_list() for command in ("target current", "target verify", "target adopt")),
        }]
    ok = all(c["ok"] for c in checks)
    return emit(
        make(ok, "self-test", f"{sum(c['ok'] for c in checks)}/{len(checks)} checks passed", data={"checks": checks}),
        compact=args.compact,
    )


def cmd_version(args: argparse.Namespace) -> int:
    return emit(make(True, "version", f"agent-browser-cli {VERSION}", data={"version": VERSION}), compact=args.compact)
