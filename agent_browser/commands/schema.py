from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from agent_browser import bridge, cdp
from agent_browser.config import ARTIFACT_DIR, BRIDGE_PORT, CHROME_PORT, CHROME_PROFILE, EXTENSION_DIR, MAX_OWNED_TABS, STATE_DIR
from agent_browser.envelope import emit, make
from agent_browser.state import read_leases, read_owned_tabs


def cmd_schema_list() -> list[str]:
    return ["doctor", "schema", "self-test", "audit", "bridge-up", "bridge-health", "bridge-state", "chrome-state", "chrome-show", "chrome-hide", "extension-path", "ext-path", "engine doctor", "live start", "live sessions", "live cookies", "cookie-sync", "sync-user-session", "download", "upload", "tabs-cleanup", "browser-hygiene", "browser-cdp-command", "list-tabs", "tabs", "open-new-tab", "new-tab", "scan-page", "scan", "close-tab", "target resolve", "target release", "target protect", "task open-observe", "task extract", "task download", "task upload", "observe", "act", "open-and-scan", "page-fetch", "wait-page", "site guide"]


def cmd_schema(args: argparse.Namespace) -> int:
    aliases = {"list-tabs": ["tabs"], "open-new-tab": ["new-tab"], "scan-page": ["scan"], "extension-path": ["ext-path"], "cookie-sync": ["sync-user-session"], "upload": ["task upload"], "download": ["task download"], "browser-hygiene": ["tabs-cleanup with phase"]}
    data = {"commands": cmd_schema_list(), "aliases": aliases, "schema": "ab.envelope.v1", "mcpRuntimeUsed": False, "legacyRuntime": "removed", "removedCommands": ["fetch", "network", "snapshot", "execute-js", "start", "_serve"], "retiredPolicy": "old aliases return legacy_command_removed with recovery; native commands stay authoritative", "maxOwnedTabs": MAX_OWNED_TABS, "targetLifecycle": {"leaseApi": ["target resolve", "target release", "target protect"], "state": "target-leases.json", "defaultCleanup": "owned expired/overflow only; post also closes unprotected temp leases"}}
    return emit(make(True, "schema", "agent-browser command schema", data=data), compact=args.compact)


def cmd_extension_path(args: argparse.Namespace) -> int:
    ext = bridge._windows_extension_dir()
    source_win = bridge._wsl_to_windows_path(EXTENSION_DIR)
    data = {"sourcePath": str(EXTENSION_DIR), "sourceWindowsPath": source_win, "windowsPath": ext.get("windows_path"), "wslPath": ext.get("wsl_path"), "manifest": ext.get("manifest"), "loadable": bool(ext.get("ok")), "windowsLoadable": bool(ext.get("windows_path") and str(ext.get("windows_path"))[:1].isalpha() and ":\\" in str(ext.get("windows_path"))), "details": ext}
    failure = None if ext.get("ok") else {"error_class": "extension_not_loadable", "symptoms": [ext.get("error", "")], "recovery": {"command": "agent-browser-cli bridge-up --force-restart --compact"}}
    return emit(make(bool(ext.get("ok")), "extension-path", "extension path resolved" if ext.get("ok") else "extension path unavailable", data=data, failure=failure), compact=args.compact)


def cmd_bridge_state(args: argparse.Namespace) -> int:
    from agent_browser.state import read_bridge_state
    state = read_bridge_state(); ok = bool(state.get("ok")) and bool(cdp.version(args.port))
    data = {"live": ok, "port": args.port, "browserUrl": state.get("browser_url"), "wsEndpoint": state.get("ws_endpoint"), "chrome": state.get("chrome"), "extension": state.get("extension"), "state": state}
    return emit(make(ok, "bridge-state", "bridge state live" if ok else "bridge state stale or missing", data=data, next_command=None if ok else "agent-browser-cli bridge-up --compact"), compact=args.compact)


def cmd_chrome_state(args: argparse.Namespace) -> int:
    info = cdp.version(args.port); tabs = cdp.tabs(args.port); ext = bridge._windows_extension_dir(); launch = bridge.chrome_launch_diagnostics(CHROME_PORT)
    data = {"ok": bool(info), "port": args.port, "devtools": info, "tabs": tabs[:50], "tabCount": len(tabs), "profile": str(CHROME_PROFILE), "profileWindowsPath": bridge._wsl_to_windows_path(CHROME_PROFILE), "extension": ext, "launch": launch}
    ok = bool(info) and bool(ext.get("ok")) and bool(launch.get("agentReady", launch.get("ok")))
    failure = None if ok else {"error_class": "stale_launch_flags" if launch.get("ok") else "bridge_not_ready", "symptoms": launch.get("missingAgentFlags") or ["chrome state unavailable"], "recovery": {"command": "agent-browser-cli bridge-up --force-restart --compact"}}
    return emit(make(ok, "chrome-state", "chrome state ready" if ok else "chrome state unavailable", data=data, next_command=None if ok else "agent-browser-cli bridge-up --force-restart --compact", failure=failure), compact=args.compact)


def cmd_doctor(args: argparse.Namespace) -> int:
    ext = bridge._windows_extension_dir(); devtools = bool(cdp.version(BRIDGE_PORT)); launch = bridge.chrome_launch_diagnostics(CHROME_PORT) if devtools else {"ok": False, "error": "devtools unreachable"}
    launch_ready = bool(launch.get("agentReady", launch.get("ok"))) if devtools else False
    data = {"stateDir": str(STATE_DIR), "artifactDir": str(ARTIFACT_DIR), "bridgePort": BRIDGE_PORT, "chromePort": CHROME_PORT, "devtoolsReachable": devtools, "launchAgentReady": launch_ready, "tabCount": len(cdp.tabs(BRIDGE_PORT)), "managedExtension": ext, "launch": launch, "maxOwnedTabs": MAX_OWNED_TABS}
    ok = devtools and bool(ext.get("ok")) and launch_ready
    recovery = "agent-browser-cli bridge-up --force-restart --compact" if devtools and launch.get("ok") and not launch_ready else "agent-browser-cli bridge-up --compact"
    error_class = "stale_launch_flags" if devtools and launch.get("ok") and not launch_ready else ("bridge_not_ready" if not devtools else "extension_not_loadable")
    symptoms = launch.get("missingAgentFlags") if error_class == "stale_launch_flags" else ["devtools unreachable" if not devtools else str(ext.get("error") or "extension unavailable")]
    failure = None if ok else {"error_class": error_class, "symptoms": symptoms, "recovery": {"command": recovery}}
    return emit(make(ok, "doctor", "doctor ready" if ok else "doctor found gaps", data=data, next_command=None if ok else recovery, failure=failure), compact=args.compact)


def cmd_self_test(args: argparse.Namespace) -> int:
    checks = [{"name": "state_dir_parent", "ok": STATE_DIR.parent.exists()}, {"name": "package_facade", "ok": Path(__file__).exists()}, {"name": "pyproject", "ok": (Path(__file__).resolve().parents[2] / "pyproject.toml").exists()}, {"name": "extension_source_canonical", "ok": EXTENSION_DIR.exists() and (EXTENSION_DIR / "manifest.json").exists()}]
    ok = all(c["ok"] for c in checks)
    return emit(make(ok, "self-test", f"{sum(c['ok'] for c in checks)}/{len(checks)} checks passed", data={"checks": checks}), compact=args.compact)


def _scan_text_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in [*root.glob("*.py"), *root.glob("*.toml"), *root.glob("agent_browser/**/*.py"), *root.glob("agent_browser/extension/*")]:
        if path.is_file() and "__pycache__" not in path.parts:
            out.append(path)
    return out


def cmd_audit(args: argparse.Namespace) -> int:
    root = Path(__file__).resolve().parents[2]
    module_lines = {str(path.relative_to(root)): len(path.read_text(encoding="utf-8").splitlines()) for path in (root / "agent_browser").rglob("*.py") if "__pycache__" not in path.parts}
    commands = cmd_schema_list(); text_files = _scan_text_files(root)
    mc = chr(109) + chr(99) + chr(112)
    residue_patterns = ["agent-browser-" + mc, "TM" + "WebDriver", "T" + "MWD", "ljq" + "_driver", "legacy" + "Runtime", "external " + "runtime"]
    residue_hits = []
    hardcoded_hits = []
    for path in text_files:
        body = path.read_text(encoding="utf-8", errors="replace")
        for pat in residue_patterns:
            if pat.lower() in body.lower() and str(path.relative_to(root)) != "agent_browser/commands/schema.py":
                residue_hits.append({"path": str(path.relative_to(root)), "pattern": pat})
        home_pat = "/home/" + "sophomores"
        win_pat = "/mnt/c/Users/" + "Sophomores"
        drive_pat = "C:" + "\\Users\\" + "Sophomores"
        for pat in (home_pat, win_pat, drive_pat):
            if pat in body: hardcoded_hits.append({"path": str(path.relative_to(root)), "pattern": pat})
    ext_info = bridge._windows_extension_dir()
    bridge_info = cdp.version(BRIDGE_PORT)
    launch = bridge.chrome_launch_diagnostics(CHROME_PORT) if bridge_info else {"ok": False, "error": "bridge unavailable"}
    readability_asset = root / "agent_browser" / "vendor" / "readability" / "Readability.js"
    pyproject = root / "pyproject.toml"
    package_data_ok = 'vendor/readability/*' in pyproject.read_text(encoding="utf-8", errors="replace") if pyproject.exists() else False
    commands_required = ["act", "observe", "page-fetch", "wait-page", "task extract", "task download", "task upload", "list-tabs", "close-tab", "target resolve", "target release", "target protect", "upload", "scan-page", "site guide", "engine doctor"]
    checks = [
        {"name": "bridge_ready", "ok": bool(bridge_info), "required": False},
        {"name": "runtime_launch_agent_ready", "ok": (not bridge_info) or bool(launch.get("agentReady", launch.get("ok"))), "launch": launch, "required": bool(bridge_info)},
        {"name": "module_line_limit", "ok": all(v < 800 for v in module_lines.values()), "max": max(module_lines.values() or [0]), "required": True},
        {"name": "extension_source_canonical", "ok": str(EXTENSION_DIR).endswith("agent_browser/extension") and (EXTENSION_DIR / "manifest.json").exists(), "source": str(EXTENSION_DIR), "required": True},
        {"name": "extension_windows_loadable", "ok": bool(ext_info.get("ok")), "required": True},
        {"name": "owned_tabs_state", "ok": isinstance(read_owned_tabs(), list), "required": True},
        {"name": "target_lease_state", "ok": isinstance(read_leases().get("leases"), list), "required": True},
        {"name": "command_surface", "ok": all(cmd in commands for cmd in commands_required), "required": True, "requiredCommands": commands_required},
        {"name": "readability_vendor_asset", "ok": readability_asset.exists(), "required": True, "path": str(readability_asset.relative_to(root)), "bytes": readability_asset.stat().st_size if readability_asset.exists() else 0},
        {"name": "readability_package_data", "ok": package_data_ok, "required": True},
        {"name": "retired_runtime_residue", "ok": not residue_hits, "hits": residue_hits[:20], "required": True},
        {"name": "hardcoded_personal_paths", "ok": not hardcoded_hits, "hits": hardcoded_hits[:20], "required": True},
    ]
    required = [c for c in checks if c.get("required", True)]; ok = all(c["ok"] for c in required); score = round(10 * sum(c["ok"] for c in required) / max(len(required), 1), 2)
    data = {"checks": checks, "score": score, "liveReady": bool(bridge_info), "moduleLines": module_lines, "lineLimitPolicy": "package modules <800 lines", "mcpRuntimeUsed": False, "legacyRuntime": "removed", "removedCommands": ["fetch", "network", "snapshot", "execute-js", "start", "_serve"]}
    next_cmd = None if ok else ("agent-browser-cli bridge-up --force-restart --compact" if bridge_info else "agent-browser-cli bridge-up --compact")
    return emit(make(ok, "audit", "audit completed" if ok else "audit found gaps", data=data, next_command=next_cmd), compact=args.compact)
