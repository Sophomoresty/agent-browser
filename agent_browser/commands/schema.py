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
        "reverseRuntime": {
            "contextSchema": "reverse-context.v1",
            "commands": [
                "network start",
                "network list",
                "network inspect",
                "network diff",
                "network command",
                "correlate"],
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


