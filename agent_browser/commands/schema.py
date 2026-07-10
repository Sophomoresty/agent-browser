from __future__ import annotations

import argparse
import re
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any

from agent_browser import bridge, cdp
from agent_browser.config import (
    ARTIFACT_DIR,
    BRIDGE_PORT,
    CHROME_PORT,
    CHROME_PROFILE,
    EXTENSION_DIR,
    MAX_OWNED_TABS,
    SESSION_ID,
    STATE_DIR,
    VERSION,
)
from agent_browser.envelope import emit, make
from agent_browser.state import read_leases, read_owned_tabs, state_database_info


def cmd_schema_list() -> list[str]:
    return [
        "version",
        "doctor",
        "schema",
        "self-test",
        "audit",
        "usage-audit",
        "bridge-up",
        "bridge-health",
        "bridge-state",
        "chrome-state",
        "chrome-show",
        "chrome-hide",
        "extension-path",
        "ext-path",
        "engine doctor",
        "live start",
        "live sessions",
        "live cookies",
        "network start",
        "network list",
        "network inspect",
        "network diff",
        "network body",
        "network command",
        "network stop",
        "correlate",
        "storage-find",
        "cookie-sync",
        "sync-user-session",
        "download",
        "upload",
        "tabs-cleanup",
        "browser-hygiene",
        "browser-cdp-command",
        "list-tabs",
        "tabs",
        "open-new-tab",
        "new-tab",
        "scan-page",
        "scan",
        "close-tab",
        "target resolve",
        "target current",
        "target verify",
        "target adopt",
        "target release",
        "target protect",
        "session current",
        "session list",
        "session destroy",
        "session gc",
        "task open-observe",
        "task extract",
        "task download",
        "task upload",
        "go",
        "look",
        "do",
        "eval",
        "fetch",
        "wait",
        "hook",
        "capture",
        "screenshot",
    ]


def cmd_schema(args: argparse.Namespace) -> int:
    aliases = {
        "list-tabs": ["tabs"],
        "open-new-tab": ["new-tab"],
        "scan-page": ["scan"],
        "extension-path": ["ext-path"],
        "cookie-sync": ["sync-user-session"],
        "upload": ["task upload"],
        "download": ["task download"],
        "browser-hygiene": ["tabs-cleanup with phase"],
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
        "reverseRuntime": {
            "contextSchema": "reverse-context.v1",
            "commands": [
                "network start",
                "network list",
                "network inspect",
                "network diff",
                "network command",
                "correlate",
            ],
            "diagnostics": "next_action/blockers emitted in envelope.diagnostics",
        },
        "maxOwnedTabs": MAX_OWNED_TABS,
        "targetLifecycle": {
            "leaseApi": ["target current", "target verify", "target adopt", "target release", "target protect"],
            "state": "SQLite WAL",
            "primary": "one stable tab per session; normal go navigates it",
            "secondary": "created only by --new-tab; idle TTL applies",
            "crossSessionFallback": False,
            "legacyTabs": "preserved unowned until explicit target adopt",
        },
    }
    return emit(make(True, "schema", "agent-browser command schema", data=data), compact=args.compact)


def cmd_version(args: argparse.Namespace) -> int:
    return emit(make(True, "version", f"agent-browser-cli {VERSION}", data={"version": VERSION}), compact=args.compact)


AB_CMD_RE = re.compile(r"agent-browser-cli\s+([^\n`;&|]+)")


def _recent_session_files(root: Path, *, limit: int = 12) -> list[Path]:
    sessions = root / ".codex" / "sessions"
    if not sessions.exists():
        return []
    files = sorted((p for p in sessions.rglob("*.jsonl") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[:limit]


def _iter_session_text(
    paths: list[str] | None, root: Path, *, base: Path | None = None
) -> tuple[list[tuple[Path, str]], list[str]]:
    selected: list[Path] = []
    missing: list[str] = []
    explicit = bool(paths)
    base = base or Path.cwd()
    for item in paths or []:
        if not item:
            continue
        path = Path(item).expanduser()
        if not path.is_absolute():
            path = base / path
        if path.is_dir():
            found = sorted(path.rglob("*.jsonl"))
            if found:
                selected.extend(found)
            else:
                missing.append(str(path))
        elif path.exists():
            selected.append(path)
        else:
            missing.append(str(path))
    if not selected:
        selected = [] if explicit else _recent_session_files(root)
    out: list[tuple[Path, str]] = []
    for path in selected[:80]:
        try:
            out.append((path, path.read_text(encoding="utf-8", errors="replace")))
        except Exception:
            missing.append(str(path))
    return out, missing


def _classify_ab_command(text: str) -> str | None:
    match = AB_CMD_RE.search(text)
    if not match:
        return None
    args = match.group(1).strip().split()
    if not args:
        return None
    if args[0] == "task" and len(args) > 1:
        return "task " + args[1]
    if args[0] in {"target", "live", "engine"} and len(args) > 1:
        return args[0] + " " + args[1]
    return args[0]


def _session_usage_findings(texts: list[tuple[Path, str]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    counts: dict[str, int] = {}
    by_file: list[dict[str, Any]] = []
    all_text = "\n".join(text for _, text in texts)
    for path, text in texts:
        local: dict[str, int] = {}
        for raw in AB_CMD_RE.findall(text):
            cmd = _classify_ab_command("agent-browser-cli " + raw)
            if not cmd:
                continue
            counts[cmd] = counts.get(cmd, 0) + 1
            local[cmd] = local.get(cmd, 0) + 1
        if local:
            by_file.append({"path": str(path), "commands": local})
    findings: list[dict[str, Any]] = []
    look_fetch = counts.get("look", 0) + counts.get("scan-page", 0) + counts.get("fetch", 0)
    high_level = sum(
        counts.get(k, 0)
        for k in ("task extract", "task download", "download", "task upload", "upload", "do", "browser-cdp-command")
    )
    has_jsh_handoff = bool(re.search(r"\bjsh\b|jshook", all_text, re.I))
    download_intent = bool(re.search(r"下载|\bdownload\b|文件落盘", all_text, re.I))
    reverse_intent = bool(re.search(r"reverse|replay|token|签名|hook|xhr", all_text, re.I))
    if look_fetch >= 2 and high_level == 0 and not has_jsh_handoff:
        findings.append(
            {
                "level": "P3",
                "code": "look_fetch_without_high_level",
                "summary": "look/scan-page/fetch repeated but no high-level AB command found",
                "evidence": {"lookFetch": look_fetch, "highLevel": high_level},
            }
        )
    if download_intent and counts.get("task download", 0) == 0 and counts.get("download", 0) == 0:
        findings.append(
            {
                "level": "P3",
                "code": "download_without_task_download",
                "summary": "download-like task text found without task download",
                "evidence": {"taskDownload": 0},
            }
        )
    if counts.get("cookie-sync", 0) and "--dry-run" in all_text and "--execute" not in all_text:
        findings.append(
            {
                "level": "P4",
                "code": "cookie_sync_dry_run_without_execute",
                "summary": "cookie-sync dry-run found without execute; acceptable only for read-only diagnosis",
                "evidence": {"cookieSync": counts.get("cookie-sync", 0)},
            }
        )
    if reverse_intent and counts.get("fetch", 0) > 1 and not has_jsh_handoff:
        findings.append(
            {
                "level": "P3",
                "code": "reverse_like_fetch_without_jsh",
                "summary": "reverse-like task uses repeated fetch without jsh handoff",
                "evidence": {"fetch": counts.get("fetch", 0)},
            }
        )
    summary = {"filesScanned": len(texts), "commandCounts": counts, "files": by_file[:20]}
    return findings, summary


def cmd_usage_audit(args: argparse.Namespace) -> int:
    root = Path.cwd()
    explicit_sessions = bool(getattr(args, "session", None))
    if not explicit_sessions and not (root / ".codex" / "sessions").exists():
        root = Path.home()
    texts, missing = _iter_session_text(getattr(args, "session", None), root, base=Path.cwd())
    findings, summary = _session_usage_findings(texts)
    summary["missingInputs"] = missing
    blocking = [f for f in findings if f.get("level") in {"P0", "P1", "P2", "P3"}]
    strict = bool(getattr(args, "strict", False))
    input_failure = bool(missing) or (strict and not texts)
    ok = (not blocking and not input_failure) if strict else not bool(missing)
    decision = "continue" if ok else "recover"
    data = {
        "summary": summary,
        "findings": findings,
        "blockingFindings": blocking,
        "strict": strict,
        "policy": "P3+ findings block strict usage audit; non-strict reports findings only",
    }
    if ok:
        failure = None
    elif missing or (strict and not texts):
        failure = {
            "error_class": "session_input_missing",
            "symptoms": missing or ["strict usage audit scanned 0 session files"],
            "recovery": {"command": "pass an existing session jsonl or directory via --session"},
        }
    else:
        failure = {
            "error_class": "usage_audit_blocking_findings",
            "symptoms": [f.get("summary", "") for f in blocking[:5]],
            "recovery": {
                "command": "use task extract/download/upload/do or jsh handoff according to agent-browser skill"
            },
        }
    return emit(
        make(
            ok,
            "usage-audit",
            "usage audit completed" if ok else "usage audit found blocking findings",
            data=data,
            failure=failure,
            decision=decision,
        ),
        compact=args.compact,
    )


def cmd_extension_path(args: argparse.Namespace) -> int:
    ext = bridge._windows_extension_dir()
    source_win = bridge._wsl_to_windows_path(EXTENSION_DIR)
    data = {
        "sourcePath": str(EXTENSION_DIR),
        "sourceWindowsPath": source_win,
        "windowsPath": ext.get("windows_path"),
        "wslPath": ext.get("wsl_path"),
        "manifest": ext.get("manifest"),
        "loadable": bool(ext.get("ok")),
        "windowsLoadable": bool(
            ext.get("windows_path")
            and str(ext.get("windows_path"))[:1].isalpha()
            and ":\\" in str(ext.get("windows_path"))
        ),
        "details": ext,
    }
    failure = (
        None
        if ext.get("ok")
        else {
            "error_class": "extension_not_loadable",
            "symptoms": [ext.get("error", "")],
            "recovery": {"command": "agent-browser-cli bridge-up --force-restart --compact"},
        }
    )
    return emit(
        make(
            bool(ext.get("ok")),
            "extension-path",
            "extension path resolved" if ext.get("ok") else "extension path unavailable",
            data=data,
            failure=failure,
        ),
        compact=args.compact,
    )


def cmd_bridge_state(args: argparse.Namespace) -> int:
    from agent_browser.state import read_bridge_state

    state = read_bridge_state()
    ok = bool(state.get("ok")) and bool(cdp.version(args.port))
    data = {
        "live": ok,
        "port": args.port,
        "browserUrl": state.get("browser_url"),
        "wsEndpoint": state.get("ws_endpoint"),
        "chrome": state.get("chrome"),
        "extension": state.get("extension"),
        "state": state,
    }
    return emit(
        make(
            ok,
            "bridge-state",
            "bridge state live" if ok else "bridge state stale or missing",
            data=data,
            next_command=None if ok else "agent-browser-cli bridge-up --compact",
        ),
        compact=args.compact,
    )


def cmd_chrome_state(args: argparse.Namespace) -> int:
    info = cdp.version(args.port)
    tabs = cdp.tabs(args.port)
    ext = bridge._windows_extension_dir()
    launch = bridge.chrome_launch_diagnostics(CHROME_PORT)
    data = {
        "ok": bool(info),
        "port": args.port,
        "devtools": info,
        "tabs": tabs[:50],
        "tabCount": len(tabs),
        "profile": str(CHROME_PROFILE),
        "profileWindowsPath": bridge._wsl_to_windows_path(CHROME_PROFILE),
        "extension": ext,
        "launch": launch,
    }
    ok = bool(info) and bool(ext.get("ok")) and bool(launch.get("agentReady", launch.get("ok")))
    failure = (
        None
        if ok
        else {
            "error_class": "stale_launch_flags" if launch.get("ok") else "bridge_not_ready",
            "symptoms": launch.get("missingAgentFlags") or ["chrome state unavailable"],
            "recovery": {"command": "agent-browser-cli bridge-up --force-restart --compact"},
        }
    )
    return emit(
        make(
            ok,
            "chrome-state",
            "chrome state ready" if ok else "chrome state unavailable",
            data=data,
            next_command=None if ok else "agent-browser-cli bridge-up --force-restart --compact",
            failure=failure,
        ),
        compact=args.compact,
    )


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
        "agent-browser-cli bridge-up --force-restart --compact"
        if devtools and launch.get("ok") and not launch_ready
        else "agent-browser-cli bridge-up --compact"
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
        },
    ]
    ok = all(c["ok"] for c in checks)
    return emit(
        make(ok, "self-test", f"{sum(c['ok'] for c in checks)}/{len(checks)} checks passed", data={"checks": checks}),
        compact=args.compact,
    )


def _scan_text_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in [
        *root.glob("*.py"),
        *root.glob("*.toml"),
        *root.glob("agent_browser/**/*.py"),
        *root.glob("agent_browser/extension/*"),
    ]:
        if path.is_file() and "__pycache__" not in path.parts:
            out.append(path)
    return out


def cmd_audit(args: argparse.Namespace) -> int:
    root = Path(__file__).resolve().parents[2]
    module_lines = {
        str(path.relative_to(root)): len(path.read_text(encoding="utf-8").splitlines())
        for path in (root / "agent_browser").rglob("*.py")
        if "__pycache__" not in path.parts
    }
    commands = cmd_schema_list()
    text_files = _scan_text_files(root)
    mc = chr(109) + chr(99) + chr(112)
    residue_patterns = [
        "agent-browser-" + mc,
        "TM" + "WebDriver",
        "T" + "MWD",
        "ljq" + "_driver",
        "legacy" + "Runtime",
        "external " + "runtime",
    ]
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
            if pat in body:
                hardcoded_hits.append({"path": str(path.relative_to(root)), "pattern": pat})
    ext_info = bridge._windows_extension_dir()
    bridge_info = cdp.version(BRIDGE_PORT)
    launch = (
        bridge.chrome_launch_diagnostics(CHROME_PORT) if bridge_info else {"ok": False, "error": "bridge unavailable"}
    )
    readability_asset = root / "agent_browser" / "vendor" / "readability" / "Readability.js"
    pyproject = root / "pyproject.toml"
    package_data_ok = (
        "vendor/readability/*" in pyproject.read_text(encoding="utf-8", errors="replace")
        if pyproject.exists()
        else False
    )
    commands_required = [
        "go",
        "look",
        "do",
        "eval",
        "fetch",
        "wait",
        "task extract",
        "task download",
        "task upload",
        "usage-audit",
        "list-tabs",
        "close-tab",
        "target resolve",
        "target release",
        "target protect",
        "upload",
        "scan-page",
        "engine doctor",
        "network start",
        "network list",
        "network inspect",
        "network diff",
        "correlate",
    ]
    usage_texts, usage_missing = _iter_session_text(getattr(args, "session", None), root, base=Path.cwd())
    usage_findings, usage_summary = _session_usage_findings(usage_texts)
    usage_summary["missingInputs"] = usage_missing
    usage_blocking = [f for f in usage_findings if f.get("level") in {"P0", "P1", "P2", "P3"}]
    usage_ok = not usage_blocking and not usage_missing
    checks = [
        {"name": "bridge_ready", "ok": bool(bridge_info), "required": False},
        {
            "name": "runtime_launch_agent_ready",
            "ok": (not bridge_info) or bool(launch.get("agentReady", launch.get("ok"))),
            "launch": launch,
            "required": bool(bridge_info),
        },
        {
            "name": "module_line_limit",
            "ok": all(v < 800 for v in module_lines.values()),
            "max": max(module_lines.values() or [0]),
            "required": True,
        },
        {
            "name": "extension_source_canonical",
            "ok": str(EXTENSION_DIR).endswith("agent_browser/extension") and (EXTENSION_DIR / "manifest.json").exists(),
            "source": str(EXTENSION_DIR),
            "required": True,
        },
        {"name": "extension_windows_loadable", "ok": bool(ext_info.get("ok")), "required": True},
        {"name": "owned_tabs_state", "ok": isinstance(read_owned_tabs(), list), "required": True},
        {"name": "target_lease_state", "ok": isinstance(read_leases().get("leases"), list), "required": True},
        {
            "name": "command_surface",
            "ok": all(cmd in commands for cmd in commands_required),
            "required": True,
            "requiredCommands": commands_required,
        },
        {
            "name": "usage_audit_checker",
            "ok": usage_ok,
            "required": True,
            "findings": usage_findings[:20],
            "summary": usage_summary,
            "blockingFindings": usage_blocking[:20],
        },
        {
            "name": "readability_vendor_asset",
            "ok": readability_asset.exists(),
            "required": True,
            "path": str(readability_asset.relative_to(root)),
            "bytes": readability_asset.stat().st_size if readability_asset.exists() else 0,
        },
        {"name": "readability_package_data", "ok": package_data_ok, "required": True},
        {"name": "retired_runtime_residue", "ok": not residue_hits, "hits": residue_hits[:20], "required": True},
        {"name": "hardcoded_personal_paths", "ok": not hardcoded_hits, "hits": hardcoded_hits[:20], "required": True},
    ]
    required = [c for c in checks if c.get("required", True)]
    ok = all(c["ok"] for c in required)
    score = round(10 * sum(c["ok"] for c in required) / max(len(required), 1), 2)
    data = {
        "checks": checks,
        "score": score,
        "liveReady": bool(bridge_info),
        "moduleLines": module_lines,
        "lineLimitPolicy": "package modules <800 lines",
        "mcpRuntimeUsed": False,
        "legacyRuntime": "removed",
        "removedCommands": ["page-fetch", "snapshot", "execute-js", "start", "_serve"],
        "usageAudit": {"findings": usage_findings, "blockingFindings": usage_blocking, "summary": usage_summary},
    }
    next_cmd = (
        None
        if ok
        else (
            "agent-browser-cli bridge-up --force-restart --compact"
            if bridge_info
            else "agent-browser-cli bridge-up --compact"
        )
    )
    return emit(
        make(ok, "audit", "audit completed" if ok else "audit found gaps", data=data, next_command=next_cmd),
        compact=args.compact,
    )
