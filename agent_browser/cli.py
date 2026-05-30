from __future__ import annotations

import argparse
import os
import sys

from .commands import core
from .config import BRIDGE_PORT, CDP_SESSION_PORT, CHROME_PORT, LIVE_PORT, TOOL_NAME
from .envelope import fail
from .retired import RETIRED_COMMANDS

NEW_COMMANDS = {
    "doctor",
    "schema",
    "self-test",
    "audit",
    "bridge-up",
    "bridge-health",
    "cookie-sync",
    "help",
    "browser-cdp-command",
    "tabs-cleanup",
    "browser-hygiene",
    "download",
    "upload",
    "task",
    "observe",
    "act",
    "open-and-scan",
    "page-fetch",
    "wait-page",
    "sync-user-session",
    "live",
    "chrome-show",
    "chrome-hide",
    "site",
    "bridge-state",
    "chrome-state",
    "extension-path",
    "ext-path",
    "engine",
    "usage-audit",
    "storage-find",
    "list-tabs",
    "tabs",
    "open-new-tab",
    "new-tab",
    "scan-page",
    "scan",
    "close-tab",
    "target",
    "network",
    "correlate",
    "batch",
    "screenshot",
    "diff",
    "vault",
    "daemon",
    "react",
    "perf",
    "go",
    "look",
    "do",
    "fetch",
    "eval",
    "wait",
    "hook",
    "capture",
    "adapter",
    "session",
    "proxy",
    "inspect",
    "vitals",
    "site-knowledge",
}


class AgentJsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        compact = "--compact" in sys.argv
        fail(
            "args",
            str(message),
            error_class="invalid_args",
            recovery=f"{TOOL_NAME} schema --compact",
            data={"usage": self.format_usage().strip()[:500]},
            compact=compact,
            exit_code=2,
        )
        raise SystemExit(2)


def _retired_command(args: list[str], *, compact: bool) -> int:
    command = next((a for a in args if not a.startswith("-")), "")
    recovery = RETIRED_COMMANDS.get(command, f"{TOOL_NAME} schema --compact")
    return fail(
        "args",
        f"legacy command removed: {command}",
        error_class="legacy_command_removed",
        recovery=recovery,
        data={
            "command": command,
            "policy": "AB only runs native high-level commands; use jsh for reverse tasks.",
            "replacement": recovery,
        },
        compact=compact,
        exit_code=2,
    )


def _add_filter_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("-i", "--interactive-only", action="store_true", help="Only interactive elements")
    p.add_argument("-c", "--compact-ax", action="store_true", help="Compact: ref+role+name only")
    p.add_argument("-d", "--depth", type=int, default=0, help="Max DOM depth from scope root")
    p.add_argument("-s", "--selector", default="", help="CSS selector to scope snapshot")
    p.add_argument("-u", "--include-urls", action="store_true", help="Include href on link refs")


def _add_cleanup_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--execute", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--include-unowned", action="store_true")
    p.add_argument("--url-pattern", default="")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--include-blank", dest="include_blank", action="store_true", default=False)
    p.add_argument("--no-include-blank", dest="include_blank", action="store_false")
    p.add_argument("--include-duplicates", dest="include_duplicates", action="store_true", default=False)
    p.add_argument("--no-include-duplicates", dest="include_duplicates", action="store_false")
    p.add_argument("--keep-active", dest="keep_active", action="store_true", default=True)
    p.add_argument("--no-keep-active", dest="keep_active", action="store_false")
    p.add_argument("--keep-bound", dest="keep_bound", action="store_true", default=True)
    p.add_argument("--no-keep-bound", dest="keep_bound", action="store_false")
    p.add_argument("--max-tabs", type=int, default=0)
    p.add_argument("--min-agent-owned-age-seconds", type=float, default=0.0)
    p.add_argument("--prune-stale-ownership", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = AgentJsonArgumentParser(prog=TOOL_NAME, description="Agent-facing managed Chrome browser CLI")
    parser.add_argument("--json", action="store_true", help="Compatibility no-op; JSON is default")
    parser.add_argument("--compact", action="store_true", help="Emit compact JSON")
    parser.add_argument("--max-output", type=int, default=0, help="Truncate output beyond N chars")
    parser.add_argument("--jq", default="", help="jq-like filter applied to JSON output")
    parser.add_argument("--content-boundaries", action="store_true", help="Wrap output in boundary markers")
    parser.add_argument("--allow-domains", default="", help="Comma-separated domain allowlist")
    sub = parser.add_subparsers(parser_class=AgentJsonArgumentParser, dest="command", required=True)

    p = sub.add_parser("help")
    p.set_defaults(func=core.cmd_schema)
    p = sub.add_parser("schema")
    p.set_defaults(func=core.cmd_schema)
    p = sub.add_parser("doctor")
    p.set_defaults(func=core.cmd_doctor)
    p = sub.add_parser("self-test")
    p.set_defaults(func=core.cmd_self_test)
    p = sub.add_parser("audit")
    p.add_argument("--session", action="append", default=[])
    p.set_defaults(func=core.cmd_audit)
    p = sub.add_parser("usage-audit")
    p.add_argument("--session", action="append", default=[])
    p.add_argument("--strict", action="store_true")
    p.set_defaults(func=core.cmd_usage_audit)

    p = sub.add_parser("bridge-up")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--chrome-port", type=int, default=CHROME_PORT)
    p.add_argument("--live-port", type=int, default=LIVE_PORT)
    p.add_argument("--force-restart", action="store_true")
    p.add_argument("--visible", action="store_true")
    p.add_argument("--stealth", action="store_true")
    p.set_defaults(func=core.cmd_bridge_up)
    p = sub.add_parser("bridge-health")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--live-port", type=int, default=LIVE_PORT)
    p.set_defaults(func=core.cmd_bridge_health)
    p = sub.add_parser("chrome-show")
    p.set_defaults(func=core.cmd_chrome_visibility)
    p = sub.add_parser("chrome-hide")
    p.set_defaults(func=core.cmd_chrome_visibility)
    p = sub.add_parser("bridge-state")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=core.cmd_bridge_state)
    p = sub.add_parser("chrome-state")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=core.cmd_chrome_state)
    p = sub.add_parser("extension-path", aliases=["ext-path"])
    p.add_argument("--windows", action="store_true")
    p.set_defaults(func=core.cmd_extension_path)
    p = sub.add_parser("engine")
    engine_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="engine_command", required=True)
    ed = engine_sub.add_parser("doctor")
    ed.add_argument("--port", type=int, default=BRIDGE_PORT)
    ed.set_defaults(func=core.cmd_engine)
    p = sub.add_parser("browser-cdp-command")
    p.add_argument("method")
    p.add_argument("--params-json", default="{}")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--timeout", type=float, default=10.0)
    p.set_defaults(func=core.cmd_browser_cdp_command)
    p = sub.add_parser("network")
    net_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="network_command", required=True)
    ns = net_sub.add_parser("start")
    ns.add_argument("--target-id", default="")
    ns.add_argument("--filter", default="")
    ns.add_argument("--port", type=int, default=BRIDGE_PORT)
    ns.add_argument("--session-port", type=int, default=CDP_SESSION_PORT)
    ns.set_defaults(func=core.cmd_network)
    nl = net_sub.add_parser("list")
    nl.add_argument("--target-id", default="")
    nl.add_argument("--filter", default="")
    nl.add_argument("--since", type=int, default=0)
    nl.add_argument("--limit", type=int, default=200)
    nl.add_argument("--signed-only", action="store_true")
    nl.add_argument("--session-port", type=int, default=CDP_SESSION_PORT)
    nl.set_defaults(func=core.cmd_network)
    ni = net_sub.add_parser("inspect")
    ni.add_argument("request_id")
    ni.add_argument("--target-id", default="")
    ni.add_argument("--filter", default="")
    ni.add_argument("--since", type=int, default=0)
    ni.add_argument("--limit", type=int, default=500)
    ni.add_argument("--include-body", action="store_true")
    ni.add_argument("--session-port", type=int, default=CDP_SESSION_PORT)
    ni.set_defaults(func=core.cmd_network)
    nd = net_sub.add_parser("diff")
    nd.add_argument("left")
    nd.add_argument("right")
    nd.add_argument("--target-id", default="")
    nd.add_argument("--filter", default="")
    nd.add_argument("--since", type=int, default=0)
    nd.add_argument("--limit", type=int, default=500)
    nd.add_argument("--session-port", type=int, default=CDP_SESSION_PORT)
    nd.set_defaults(func=core.cmd_network)
    nb = net_sub.add_parser("body")
    nb.add_argument("--target-id", required=True)
    nb.add_argument("--params-json", required=True)
    nb.add_argument("--session-port", type=int, default=CDP_SESSION_PORT)
    nb.set_defaults(func=core.cmd_network)
    nc = net_sub.add_parser("command")
    nc.add_argument("--target-id", required=True)
    nc.add_argument("method")
    nc.add_argument("--params-json", default="{}")
    nc.add_argument("--session-port", type=int, default=CDP_SESSION_PORT)
    nc.set_defaults(func=core.cmd_network)
    nx = net_sub.add_parser("stop")
    nx.add_argument("--target-id", required=True)
    nx.add_argument("--session-port", type=int, default=CDP_SESSION_PORT)
    nx.set_defaults(func=core.cmd_network)
    p = sub.add_parser("correlate")
    p.add_argument("--domain", default="")
    p.add_argument("--url", default="")
    p.set_defaults(func=core.cmd_correlate)
    p = sub.add_parser("list-tabs", aliases=["tabs"])
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=core.cmd_list_tabs)
    p = sub.add_parser("open-new-tab", aliases=["new-tab"])
    p.add_argument("url")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=core.cmd_open_tab)
    p = sub.add_parser("scan-page", aliases=["scan"])
    p.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--since", type=int, default=0)
    p.add_argument("--timeout", type=float, default=10.0)
    _add_filter_args(p)
    p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("close-tab")
    p.add_argument("target_id")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=core.cmd_close_tab)
    p = sub.add_parser("target")
    target_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="target_command", required=True)
    tr = target_sub.add_parser("resolve")
    tr.add_argument("--target", default="current")
    tr.add_argument("--open-policy", choices=["reuse", "reuse-or-new", "new", "temp"], default="reuse")
    tr.add_argument("--owner", default="agent-browser")
    tr.add_argument("--purpose", default="general")
    tr.add_argument("--ttl-sec", type=float, default=0.0)
    tr.add_argument("--protect", action="store_true")
    tr.add_argument("--port", type=int, default=BRIDGE_PORT)
    tr.set_defaults(func=core.cmd_target)
    tr = target_sub.add_parser("release")
    tr.add_argument("--lease-id", default=None)
    tr.add_argument("--target-id", default=None)
    tr.add_argument("--close", action="store_true")
    tr.add_argument("--port", type=int, default=BRIDGE_PORT)
    tr.set_defaults(func=core.cmd_target)
    tr = target_sub.add_parser("protect")
    tr.add_argument("--target-id", required=True)
    tr.add_argument("--owner", default="agent-browser")
    tr.add_argument("--purpose", default="protected")
    tr.add_argument("--ttl-sec", type=float, default=0.0)
    tr.add_argument("--port", type=int, default=BRIDGE_PORT)
    tr.set_defaults(func=core.cmd_target)

    p = sub.add_parser("tabs-cleanup")
    _add_cleanup_args(p)
    p.set_defaults(func=core.cmd_tabs_cleanup)
    p = sub.add_parser("browser-hygiene")
    p.add_argument("--phase", choices=["pre", "post"], default="pre")
    _add_cleanup_args(p)
    p.set_defaults(func=core.cmd_tabs_cleanup)

    p = sub.add_parser("storage-find")
    p.add_argument("--origin", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--profile", default="Default")
    p.add_argument("--type", choices=["localStorage", "sessionStorage", "indexedDB", "cookies"], default="localStorage")
    p.add_argument("--decode-jwt", action="store_true")
    p.add_argument("--include-sensitive", action="store_true")
    p.add_argument("--fixture-json", default="")
    p.add_argument("--target-id", default=None)
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=core.cmd_storage_find)

    for name in ("cookie-sync", "sync-user-session"):
        p = sub.add_parser(name)
        p.add_argument("--domain", "--sync-domain", dest="domain", default=None)
        p.add_argument("--limit", type=int, default=5000)
        p.add_argument("--execute", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--all", "--all-profiles", dest="all_profiles", action="store_true")
        p.add_argument("--source", choices=["auto", "live", "sqlite"], default="auto")
        p.add_argument("--live-port", type=int, default=LIVE_PORT)
        p.set_defaults(func=core.cmd_cookie_sync)

    p = sub.add_parser("download")
    p.add_argument("url")
    p.add_argument("-o", "--output")
    p.add_argument("--filename")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--allow-direct", action="store_true")
    p.set_defaults(func=core.cmd_download)
    p = sub.add_parser("upload")
    p.add_argument("files", nargs="+")
    p.add_argument("--url", default=None)
    p.add_argument("--target-id", default=None)
    p.add_argument("--selector", default="input[type=file]")
    p.add_argument("--open-new", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--timeout", type=float, default=15.0)
    p.set_defaults(func=core.cmd_task, task_command="upload")

    p = sub.add_parser("task")
    task_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="task_command", required=True)
    td = task_sub.add_parser("download")
    td.add_argument("url")
    td.add_argument("--out-dir", required=True)
    td.add_argument("--filename", default="download.bin")
    td.add_argument("-o", "--output")
    td.add_argument("--port", type=int, default=BRIDGE_PORT)
    td.add_argument("--timeout", type=float, default=60.0)
    td.add_argument("--allow-direct", action="store_true")
    td.set_defaults(func=core.cmd_task)
    tu = task_sub.add_parser("upload")
    tu.add_argument("files", nargs="+")
    tu.add_argument("--url", default=None)
    tu.add_argument("--target-id", default=None)
    tu.add_argument("--selector", default="input[type=file]")
    tu.add_argument("--open-new", action="store_true")
    tu.add_argument("--port", type=int, default=BRIDGE_PORT)
    tu.add_argument("--timeout", type=float, default=15.0)
    tu.set_defaults(func=core.cmd_task)
    tp = task_sub.add_parser("open-observe")
    tp.add_argument("url", nargs="?")
    tp.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all")
    tp.add_argument("--port", type=int, default=BRIDGE_PORT)
    tp.add_argument("--limit", type=int, default=30)
    tp.add_argument("--timeout", type=float, default=10.0)
    tp.set_defaults(func=core.cmd_task)
    tp = task_sub.add_parser("extract")
    tp.add_argument("url", nargs="?")
    tp.add_argument(
        "--mode", choices=["text", "links", "images", "tables", "json", "adapter", "article"], default="text"
    )
    tp.add_argument("--goal", default=None)
    tp.add_argument("--out-dir", default=None)
    tp.add_argument("--port", type=int, default=BRIDGE_PORT)
    tp.add_argument("--limit", type=int, default=30)
    tp.add_argument("--timeout", type=float, default=10.0)
    tp.set_defaults(func=core.cmd_task)

    p = sub.add_parser("observe")
    p.add_argument("--url", default=None)
    p.add_argument("--target-id", default=None)
    p.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--since", type=int, default=0)
    p.add_argument("--timeout", type=float, default=10.0)
    _add_filter_args(p)
    p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("act")
    p.add_argument("--action", default=None)
    p.add_argument("--ref", default=None)
    p.add_argument("--value", default=None)
    p.add_argument("--monitor", action="store_true")
    p.add_argument("positional_action", nargs="?")
    p.set_defaults(func=core.cmd_act)
    p = sub.add_parser("open-and-scan")
    p.add_argument("url")
    p.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all")
    p.add_argument("--engine", choices=["chrome", "camofox"], default="chrome")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--since", type=int, default=0)
    p.add_argument("--timeout", type=float, default=10.0)
    _add_filter_args(p)
    p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("page-fetch")
    p.add_argument("fetch_url")
    p.add_argument("--url", dest="page_url", default=None)
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--max-chars", type=int, default=20000)
    p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("wait-page")
    p.add_argument("--url", default=None)
    p.add_argument("--target-id", default=None)
    p.add_argument("--until", choices=["load", "selector", "text", "network-idle"], default="load")
    p.add_argument("--value", default=None)
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=core.cmd_wait_page)

    p = sub.add_parser("site")
    site_sub = p.add_subparsers(dest="site_command", required=True)
    sg = site_sub.add_parser("guide")
    sg.add_argument("domain")
    sg.set_defaults(func=core.cmd_site)

    p = sub.add_parser("live")
    live_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="live_command", required=True)
    lp = live_sub.add_parser("start")
    lp.add_argument("--port", type=int, default=LIVE_PORT)
    lp.set_defaults(func=core.cmd_live)
    lp = live_sub.add_parser("sessions")
    lp.add_argument("--port", type=int, default=LIVE_PORT)
    lp.set_defaults(func=core.cmd_live)
    lp = live_sub.add_parser("cookies")
    lp.add_argument("--domain", default=None)
    lp.add_argument("--limit", type=int, default=300)
    lp.add_argument("--port", type=int, default=LIVE_PORT)
    lp.set_defaults(func=core.cmd_live)

    from agent_browser.commands.batch import cmd_batch

    p = sub.add_parser("batch")
    p.add_argument("--commands", default=None, help="JSON array of commands")
    p.add_argument("--stop-on-error", action="store_true", default=True)
    p.add_argument("--no-stop-on-error", dest="stop_on_error", action="store_false")
    p.add_argument("--parallel", action="store_true", help="Run all commands in parallel")
    p.set_defaults(func=cmd_batch)

    from agent_browser.commands.screenshot import cmd_screenshot

    p = sub.add_parser("screenshot")
    p.add_argument("--annotate", action="store_true", default=True)
    p.add_argument("--no-annotate", dest="annotate", action="store_false")
    p.add_argument("--full-page", action="store_true")
    p.add_argument("--output", "-o", default=None)
    p.add_argument("--url", default=None)
    p.add_argument("--target-id", default=None)
    p.add_argument("--agent", action="store_true")
    p.add_argument("--inline", action="store_true", help="return PNG as a base64 data URI for one-step agent viewing")
    p.add_argument("--inline-max-bytes", type=int, default=1500000)
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--timeout", type=float, default=15.0)
    p.set_defaults(func=cmd_screenshot)

    from agent_browser.commands.diff import cmd_diff

    p = sub.add_parser("diff")
    p.add_argument("--before-seq", type=int, default=0)
    p.add_argument("--after-seq", type=int, default=0)
    p.add_argument("--url1", default=None)
    p.add_argument("--url2", default=None)
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--timeout", type=float, default=10.0)
    _add_filter_args(p)
    p.set_defaults(func=cmd_diff)

    from agent_browser.commands.vault_cmds import cmd_vault

    p = sub.add_parser("vault")
    vault_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="vault_command", required=True)
    va = vault_sub.add_parser("add")
    va.add_argument("--name", required=True)
    va.add_argument("--username", required=True)
    va.add_argument("--password", required=True)
    va.set_defaults(func=cmd_vault)
    vr = vault_sub.add_parser("remove")
    vr.add_argument("--name", required=True)
    vr.set_defaults(func=cmd_vault)
    vl = vault_sub.add_parser("list")
    vl.set_defaults(func=cmd_vault)
    ve = vault_sub.add_parser("export")
    ve.add_argument("--format", choices=["env", "json"], default="env")
    ve.add_argument("--output", "-o", default=None)
    ve.set_defaults(func=cmd_vault)
    vi = vault_sub.add_parser("import")
    vi.add_argument("--source", required=True)
    vi.set_defaults(func=cmd_vault)
    vn = vault_sub.add_parser("login")
    vn.add_argument("--name", required=True)
    vn.add_argument("--url", required=True)
    vn.add_argument("--port", type=int, default=BRIDGE_PORT)
    vn.set_defaults(func=cmd_vault)

    from agent_browser.commands.daemon_cmds import cmd_daemon

    p = sub.add_parser("daemon")
    daemon_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="daemon_command", required=True)
    ds = daemon_sub.add_parser("start")
    ds.set_defaults(func=cmd_daemon)
    dt = daemon_sub.add_parser("stop")
    dt.set_defaults(func=cmd_daemon)
    dx = daemon_sub.add_parser("status")
    dx.set_defaults(func=cmd_daemon)

    from agent_browser.commands.inspect import cmd_perf, cmd_react

    p = sub.add_parser("react")
    react_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="react_command", required=True)
    rt = react_sub.add_parser("tree")
    rt.add_argument("--url", default=None)
    rt.add_argument("--target-id", default=None)
    rt.add_argument("--port", type=int, default=BRIDGE_PORT)
    rt.set_defaults(func=cmd_react)

    p = sub.add_parser("perf")
    perf_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="perf_command", required=True)
    pv = perf_sub.add_parser("vitals")
    pv.add_argument("--url", default=None)
    pv.add_argument("--target-id", default=None)
    pv.add_argument("--port", type=int, default=BRIDGE_PORT)
    pv.set_defaults(func=cmd_perf)

    from agent_browser.facade import cmd_capture, cmd_do, cmd_eval, cmd_fetch, cmd_go, cmd_hook, cmd_look, cmd_wait

    p = sub.add_parser("go")
    p.add_argument("url")
    p.add_argument("--do", default=None, dest="do")
    p.add_argument("--wait", default=None, dest="wait_for")
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_go)
    p = sub.add_parser("look")
    p.add_argument("--selector", "-s", default="")
    p.add_argument("--depth", "-d", type=int, default=0)
    p.add_argument("--limit", type=int, default=80)
    p.add_argument("--all", action="store_true")
    p.add_argument("--simplified", action="store_true")
    p.add_argument("--a11y", action="store_true", help="Use accessibility tree for refs")
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_look)
    p = sub.add_parser("do")
    p.add_argument("ref", nargs="?", default=None)
    p.add_argument("action", nargs="?", default="click")
    p.add_argument("--value", default=None)
    p.add_argument("--batch", default=None, help='JSON array of steps: [{"ref":"@e1","action":"fill","value":"x"},...]')
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_do)
    p = sub.add_parser("fetch")
    p.add_argument("url")
    p.add_argument("--max-chars", type=int, default=20000)
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_fetch)
    p = sub.add_parser("eval")
    p.add_argument("expression")
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_eval)
    p = sub.add_parser("wait")
    p.add_argument("condition")
    p.add_argument("--value", default=None)
    p.add_argument("--timeout", type=float, default=15.0)
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_wait)
    p = sub.add_parser("hook")
    p.add_argument("pattern", nargs="?", default="*")
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_hook)
    p = sub.add_parser("capture")
    p.add_argument("--filter", default="")
    p.add_argument("--agent", action="store_true")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.set_defaults(func=cmd_capture)

    # v1.0: adapter commands
    from agent_browser.commands.adapter_cmds import register_adapter_parser

    register_adapter_parser(sub)

    # v1.0: session commands
    def _cmd_session(args):
        from agent_browser.envelope import emit, make
        from agent_browser.session import get_session_manager

        mgr = get_session_manager()
        sc = getattr(args, "session_command", "")
        if sc == "create":
            s = mgr.create(args.name, proxy=getattr(args, "proxy", None))
            return emit(
                make(
                    True,
                    "session.create",
                    f"session {s.name} on port {s.port}",
                    data={"name": s.name, "port": s.port, "pid": s.pid},
                ),
                compact=args.compact,
            )
        elif sc == "list":
            return emit(
                make(True, "session.list", "sessions", data={"sessions": mgr.list_sessions()}), compact=args.compact
            )
        elif sc == "destroy":
            ok = mgr.destroy(args.name)
            return emit(
                make(ok, "session.destroy", f"{'destroyed' if ok else 'not found'}: {args.name}"), compact=args.compact
            )
        return emit(make(False, "session", "unknown subcommand"), compact=args.compact)

    sp = sub.add_parser("session")
    ss = sp.add_subparsers(parser_class=AgentJsonArgumentParser, dest="session_command", required=True)
    sc = ss.add_parser("create")
    sc.add_argument("name")
    sc.add_argument("--proxy", default=None)
    sc.set_defaults(func=_cmd_session)
    sl = ss.add_parser("list")
    sl.set_defaults(func=_cmd_session)
    sd = ss.add_parser("destroy")
    sd.add_argument("name")
    sd.set_defaults(func=_cmd_session)

    # v1.0: proxy commands
    def _cmd_proxy(args):
        from agent_browser import proxy as px
        from agent_browser.envelope import emit, make

        pc = getattr(args, "proxy_command", "")
        if pc == "set":
            r = px.set_proxy(args.url)
            return emit(make(True, "proxy.set", r.get("proxy", ""), data=r), compact=args.compact)
        elif pc == "get":
            p = px.get_proxy()
            return emit(make(True, "proxy.get", p or "none", data={"proxy": p}), compact=args.compact)
        elif pc == "clear":
            r = px.clear_proxy()
            return emit(make(True, "proxy.clear", "cleared", data=r), compact=args.compact)
        elif pc == "rotate":
            r = px.rotate_proxy()
            return emit(make(r.get("ok", False), "proxy.rotate", r.get("proxy", ""), data=r), compact=args.compact)
        return 0

    pp = sub.add_parser("proxy")
    ps = pp.add_subparsers(parser_class=AgentJsonArgumentParser, dest="proxy_command", required=True)
    pset = ps.add_parser("set")
    pset.add_argument("url")
    pset.set_defaults(func=_cmd_proxy)
    pget = ps.add_parser("get")
    pget.set_defaults(func=_cmd_proxy)
    pcl = ps.add_parser("clear")
    pcl.set_defaults(func=_cmd_proxy)
    prot = ps.add_parser("rotate")
    prot.set_defaults(func=_cmd_proxy)

    # v1.0: inspect command (unified React/Vue)
    def _cmd_inspect(args):
        from agent_browser.commands.core import _resolve_target_id
        from agent_browser.envelope import emit, make
        from agent_browser.inspector import inspect_auto

        target_id = _resolve_target_id(args)
        if not target_id:
            return emit(make(False, "inspect", "no target"), compact=args.compact)
        result = inspect_auto(target_id, max_depth=getattr(args, "depth", 5), chrome_port=CHROME_PORT)
        return emit(
            make(result.get("ok", False), "inspect", result.get("framework", "unknown"), data=result),
            compact=args.compact,
        )

    pi = sub.add_parser("inspect")
    pi.add_argument("--react", action="store_true")
    pi.add_argument("--vue", action="store_true")
    pi.add_argument("--depth", type=int, default=5)
    pi.add_argument("--port", type=int, default=BRIDGE_PORT)
    pi.add_argument("--target-id", default=None)
    pi.set_defaults(func=_cmd_inspect)

    # v1.0: vitals command
    def _cmd_vitals(args):
        from agent_browser.commands.core import _resolve_target_id
        from agent_browser.envelope import emit, make
        from agent_browser.vitals import collect_vitals

        target_id = _resolve_target_id(args)
        if not target_id:
            return emit(make(False, "vitals", "no target"), compact=args.compact)
        result = collect_vitals(target_id, chrome_port=CHROME_PORT)
        return emit(make(result.get("ok", False), "vitals", "collected", data=result), compact=args.compact)

    pv = sub.add_parser("vitals")
    pv.add_argument("--port", type=int, default=BRIDGE_PORT)
    pv.add_argument("--target-id", default=None)
    pv.set_defaults(func=_cmd_vitals)

    # v1.0: site-knowledge command
    def _cmd_site_knowledge(args):
        from agent_browser.envelope import emit, make
        from agent_browser.reverse_context import get_context

        skc = getattr(args, "sk_command", "")
        domain = getattr(args, "domain", "")
        if skc == "show":
            ctx = get_context(domain)
            return emit(make(True, "site-knowledge.show", domain, data=ctx), compact=args.compact)
        return emit(make(False, "site-knowledge", "unknown subcommand"), compact=args.compact)

    sk = sub.add_parser("site-knowledge")
    sks = sk.add_subparsers(parser_class=AgentJsonArgumentParser, dest="sk_command", required=True)
    skshow = sks.add_parser("show")
    skshow.add_argument("domain")
    skshow.set_defaults(func=_cmd_site_knowledge)

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    compact = "--compact" in argv or bool(os.environ.get("AGENT_BROWSER_COMPACT"))
    cleaned = [a for a in argv if a != "--compact"]

    # Find command: skip flag values (args following --jq, --max-output, --allow-domains)
    flags_with_values = {"--jq", "--max-output", "--allow-domains"}
    command = None
    skip_next = False
    for a in cleaned:
        if skip_next:
            skip_next = False
            continue
        if a in flags_with_values:
            skip_next = True
            continue
        if not a.startswith("-"):
            command = a
            break
    if command is None and any(a in {"-h", "--help"} for a in cleaned):
        parser = build_parser()
        parser.print_help()
        return 0
    if command is None:
        return fail(
            "args",
            "missing command",
            error_class="missing_command",
            recovery=f"{TOOL_NAME} schema --compact",
            compact=compact,
            exit_code=2,
        )
    if command in NEW_COMMANDS:
        pass  # proceed to parser
    elif command in RETIRED_COMMANDS:
        return _retired_command(cleaned, compact=compact)
    else:
        return fail(
            "args",
            f"unknown command: {command}",
            error_class="unknown_command",
            recovery=f"{TOOL_NAME} schema --compact",
            compact=compact,
            exit_code=2,
        )
    parser = build_parser()
    args = parser.parse_args(cleaned)
    args.compact = compact or bool(getattr(args, "compact", False))
    args.max_output = int(getattr(args, "max_output", 0) or 0)
    args.content_boundaries = bool(getattr(args, "content_boundaries", False))
    args.allow_domains = str(getattr(args, "allow_domains", "") or "")
    jq_filter = str(getattr(args, "jq", "") or "")

    from agent_browser.envelope import set_emit_globals

    set_emit_globals(max_output=args.max_output, content_boundaries=args.content_boundaries, jq_filter=jq_filter)

    if args.allow_domains and hasattr(args, "url") and getattr(args, "url", None):
        from agent_browser.security import check_domain

        domains = [d.strip() for d in args.allow_domains.split(",") if d.strip()]
        check = check_domain(args.url, domains)
        if not check["allowed"]:
            return fail(
                "security",
                f"domain not allowed: {check.get('host', '')}",
                error_class="policy_violation",
                recovery=f"allowed domains: {','.join(domains)}",
                data=check,
                compact=args.compact,
                exit_code=1,
            )

    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        return fail(getattr(args, "command", "unknown"), str(exc), compact=args.compact)


if __name__ == "__main__":
    raise SystemExit(main())
