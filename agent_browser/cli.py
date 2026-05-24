from __future__ import annotations

import argparse
import sys
from .commands import core
from .config import BRIDGE_PORT, CHROME_PORT, CDP_SESSION_PORT, LIVE_PORT, TOOL_NAME
from .envelope import fail

NEW_COMMANDS = {
    "doctor", "schema", "self-test", "audit", "bridge-up", "bridge-health", "cookie-sync", "help",
    "browser-cdp-command", "tabs-cleanup", "browser-hygiene", "download", "upload", "task", "observe",
    "act", "open-and-scan", "page-fetch", "wait-page", "sync-user-session", "live", "chrome-show", "chrome-hide", "site",
    "bridge-state", "chrome-state", "extension-path", "ext-path", "engine", "usage-audit", "storage-find",
    "list-tabs", "tabs", "open-new-tab", "new-tab", "scan-page", "scan", "close-tab", "target", "network", "correlate",
}

RETIRED_COMMANDS = {
    "start": "agent-browser-cli bridge-up --compact",
    "stop": "agent-browser-cli tabs-cleanup --execute --compact",
    "restart": "agent-browser-cli bridge-up --force-restart --compact",
    "status": "agent-browser-cli bridge-health --compact",
    "logs": "agent-browser-cli doctor --compact",
    "wait-tabs": "agent-browser-cli bridge-health --compact",
    "switch-tab": "agent-browser-cli observe --url <url> --compact",
    "open-url": "agent-browser-cli open-and-scan <url> --compact",
    "open": "agent-browser-cli open-and-scan <url> --compact",
    "execute-js": "agent-browser-cli browser-cdp-command Runtime.evaluate --params-json '{\"expression\":\"...\"}' --compact",
    "js": "agent-browser-cli browser-cdp-command Runtime.evaluate --params-json '{\"expression\":\"...\"}' --compact",
    "cdp-command": "agent-browser-cli browser-cdp-command <method> --params-json '{}' --compact",
    "cdp-batch": "agent-browser-cli browser-cdp-command <method> --params-json '{}' --compact",
    "get-cookies": "agent-browser-cli cookie-sync --domain <domain> --dry-run --compact",
    "cookies": "agent-browser-cli cookie-sync --domain <domain> --dry-run --compact",
    "list-extensions": "agent-browser-cli bridge-health --compact",
    "capture-page-screenshot": "agent-browser-cli browser-cdp-command Page.captureScreenshot --params-json '{}' --compact",
    "screenshot": "agent-browser-cli browser-cdp-command Page.captureScreenshot --params-json '{}' --compact",
    "fetch": "agent-browser-cli page-fetch <url> --url <page-url> --compact",
    "console": "jsh cdp capture-current --filter console --compact",
    "errors": "jsh cdp capture-current --filter error --compact",
    "trace": "agent-browser-cli observe --mode refs --compact",
    "snapshot": "agent-browser-cli observe --mode refs --compact",
    "click": "agent-browser-cli act --action click --ref @1 --compact",
    "hover": "agent-browser-cli act --action click --ref @1 --compact",
    "check": "agent-browser-cli act --action click --ref @1 --compact",
    "uncheck": "agent-browser-cli act --action click --ref @1 --compact",
    "fill": "agent-browser-cli act --action fill --ref @1 --value <value> --compact",
    "type": "agent-browser-cli act --action fill --ref @1 --value <value> --compact",
    "select": "agent-browser-cli act --action fill --ref @1 --value <value> --compact",
    "get": "agent-browser-cli act --action get --ref @1 --compact",
    "press": "agent-browser-cli act --action press --ref @1 --value Enter --compact",
    "scroll": "agent-browser-cli act --action scroll --ref @1 --compact",
    "wait": "agent-browser-cli wait-page --until load --compact",
    "back": "agent-browser-cli browser-cdp-command Page.navigateToHistoryEntry --params-json '{}' --compact",
    "forward": "agent-browser-cli browser-cdp-command Page.navigateToHistoryEntry --params-json '{}' --compact",
    "refresh": "agent-browser-cli browser-cdp-command Page.reload --params-json '{}' --compact",
    "guide": "agent-browser-cli schema --compact",
    "discourse-extract": "agent-browser-cli task extract <url> --mode text --compact",
    "bind": "agent-browser-cli observe --url <url> --compact",
    "unbind": "agent-browser-cli tabs-cleanup --compact",
    "bindings": "agent-browser-cli list-tabs --compact",
    "print-to-pdf": "agent-browser-cli browser-cdp-command Page.printToPDF --params-json '{}' --compact",
    "_serve": "agent-browser-cli bridge-up --compact",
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
    sub = parser.add_subparsers(parser_class=AgentJsonArgumentParser, dest="command", required=True)

    p = sub.add_parser("help"); p.set_defaults(func=core.cmd_schema)
    p = sub.add_parser("schema"); p.set_defaults(func=core.cmd_schema)
    p = sub.add_parser("doctor"); p.set_defaults(func=core.cmd_doctor)
    p = sub.add_parser("self-test"); p.set_defaults(func=core.cmd_self_test)
    p = sub.add_parser("audit"); p.add_argument("--session", action="append", default=[]); p.set_defaults(func=core.cmd_audit)
    p = sub.add_parser("usage-audit"); p.add_argument("--session", action="append", default=[]); p.add_argument("--strict", action="store_true"); p.set_defaults(func=core.cmd_usage_audit)

    p = sub.add_parser("bridge-up"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--chrome-port", type=int, default=CHROME_PORT); p.add_argument("--live-port", type=int, default=LIVE_PORT); p.add_argument("--force-restart", action="store_true"); p.add_argument("--visible", action="store_true"); p.add_argument("--stealth", action="store_true"); p.set_defaults(func=core.cmd_bridge_up)
    p = sub.add_parser("bridge-health"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--live-port", type=int, default=LIVE_PORT); p.set_defaults(func=core.cmd_bridge_health)
    p = sub.add_parser("chrome-show"); p.set_defaults(func=core.cmd_chrome_visibility)
    p = sub.add_parser("chrome-hide"); p.set_defaults(func=core.cmd_chrome_visibility)
    p = sub.add_parser("bridge-state"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_bridge_state)
    p = sub.add_parser("chrome-state"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_chrome_state)
    p = sub.add_parser("extension-path", aliases=["ext-path"]); p.add_argument("--windows", action="store_true"); p.set_defaults(func=core.cmd_extension_path)
    p = sub.add_parser("engine")
    engine_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="engine_command", required=True)
    ed = engine_sub.add_parser("doctor"); ed.add_argument("--port", type=int, default=BRIDGE_PORT); ed.set_defaults(func=core.cmd_engine)
    p = sub.add_parser("browser-cdp-command"); p.add_argument("method"); p.add_argument("--params-json", default="{}"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_browser_cdp_command)
    p = sub.add_parser("network")
    net_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="network_command", required=True)
    ns = net_sub.add_parser("start"); ns.add_argument("--target-id", default=""); ns.add_argument("--filter", default=""); ns.add_argument("--port", type=int, default=BRIDGE_PORT); ns.add_argument("--session-port", type=int, default=CDP_SESSION_PORT); ns.set_defaults(func=core.cmd_network)
    nl = net_sub.add_parser("list"); nl.add_argument("--target-id", default=""); nl.add_argument("--filter", default=""); nl.add_argument("--since", type=int, default=0); nl.add_argument("--limit", type=int, default=200); nl.add_argument("--signed-only", action="store_true"); nl.add_argument("--session-port", type=int, default=CDP_SESSION_PORT); nl.set_defaults(func=core.cmd_network)
    ni = net_sub.add_parser("inspect"); ni.add_argument("request_id"); ni.add_argument("--target-id", default=""); ni.add_argument("--filter", default=""); ni.add_argument("--since", type=int, default=0); ni.add_argument("--limit", type=int, default=500); ni.add_argument("--include-body", action="store_true"); ni.add_argument("--session-port", type=int, default=CDP_SESSION_PORT); ni.set_defaults(func=core.cmd_network)
    nd = net_sub.add_parser("diff"); nd.add_argument("left"); nd.add_argument("right"); nd.add_argument("--target-id", default=""); nd.add_argument("--filter", default=""); nd.add_argument("--since", type=int, default=0); nd.add_argument("--limit", type=int, default=500); nd.add_argument("--session-port", type=int, default=CDP_SESSION_PORT); nd.set_defaults(func=core.cmd_network)
    nb = net_sub.add_parser("body"); nb.add_argument("--target-id", required=True); nb.add_argument("--params-json", required=True); nb.add_argument("--session-port", type=int, default=CDP_SESSION_PORT); nb.set_defaults(func=core.cmd_network)
    nc = net_sub.add_parser("command"); nc.add_argument("--target-id", required=True); nc.add_argument("method"); nc.add_argument("--params-json", default="{}"); nc.add_argument("--session-port", type=int, default=CDP_SESSION_PORT); nc.set_defaults(func=core.cmd_network)
    nx = net_sub.add_parser("stop"); nx.add_argument("--target-id", required=True); nx.add_argument("--session-port", type=int, default=CDP_SESSION_PORT); nx.set_defaults(func=core.cmd_network)
    p = sub.add_parser("correlate"); p.add_argument("--domain", default=""); p.add_argument("--url", default=""); p.set_defaults(func=core.cmd_correlate)
    p = sub.add_parser("list-tabs", aliases=["tabs"]); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_list_tabs)
    p = sub.add_parser("open-new-tab", aliases=["new-tab"]); p.add_argument("url"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_open_tab)
    p = sub.add_parser("scan-page", aliases=["scan"]); p.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--limit", type=int, default=30); p.add_argument("--offset", type=int, default=0); p.add_argument("--since", type=int, default=0); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("close-tab"); p.add_argument("target_id"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_close_tab)
    p = sub.add_parser("target")
    target_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="target_command", required=True)
    tr = target_sub.add_parser("resolve"); tr.add_argument("--target", default="current"); tr.add_argument("--open-policy", choices=["reuse", "reuse-or-new", "new", "temp"], default="reuse"); tr.add_argument("--owner", default="agent-browser"); tr.add_argument("--purpose", default="general"); tr.add_argument("--ttl-sec", type=float, default=0.0); tr.add_argument("--protect", action="store_true"); tr.add_argument("--port", type=int, default=BRIDGE_PORT); tr.set_defaults(func=core.cmd_target)
    tr = target_sub.add_parser("release"); tr.add_argument("--lease-id", default=None); tr.add_argument("--target-id", default=None); tr.add_argument("--close", action="store_true"); tr.add_argument("--port", type=int, default=BRIDGE_PORT); tr.set_defaults(func=core.cmd_target)
    tr = target_sub.add_parser("protect"); tr.add_argument("--target-id", required=True); tr.add_argument("--owner", default="agent-browser"); tr.add_argument("--purpose", default="protected"); tr.add_argument("--ttl-sec", type=float, default=0.0); tr.add_argument("--port", type=int, default=BRIDGE_PORT); tr.set_defaults(func=core.cmd_target)

    p = sub.add_parser("tabs-cleanup"); _add_cleanup_args(p); p.set_defaults(func=core.cmd_tabs_cleanup)
    p = sub.add_parser("browser-hygiene"); p.add_argument("--phase", choices=["pre", "post"], default="pre"); _add_cleanup_args(p); p.set_defaults(func=core.cmd_tabs_cleanup)

    p = sub.add_parser("storage-find"); p.add_argument("--origin", required=True); p.add_argument("--key", required=True); p.add_argument("--profile", default="Default"); p.add_argument("--type", choices=["localStorage", "sessionStorage", "indexedDB", "cookies"], default="localStorage"); p.add_argument("--decode-jwt", action="store_true"); p.add_argument("--include-sensitive", action="store_true"); p.add_argument("--fixture-json", default=""); p.add_argument("--target-id", default=None); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_storage_find)

    for name in ("cookie-sync", "sync-user-session"):
        p = sub.add_parser(name); p.add_argument("--domain", "--sync-domain", dest="domain", default=None); p.add_argument("--limit", type=int, default=5000); p.add_argument("--execute", action="store_true"); p.add_argument("--dry-run", action="store_true"); p.add_argument("--all", "--all-profiles", dest="all_profiles", action="store_true"); p.add_argument("--source", choices=["auto", "live", "sqlite"], default="auto"); p.add_argument("--live-port", type=int, default=LIVE_PORT); p.set_defaults(func=core.cmd_cookie_sync)

    p = sub.add_parser("download"); p.add_argument("url"); p.add_argument("-o", "--output"); p.add_argument("--filename"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=60.0); p.add_argument("--allow-direct", action="store_true"); p.set_defaults(func=core.cmd_download)
    p = sub.add_parser("upload"); p.add_argument("files", nargs="+"); p.add_argument("--url", default=None); p.add_argument("--target-id", default=None); p.add_argument("--selector", default="input[type=file]"); p.add_argument("--open-new", action="store_true"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=15.0); p.set_defaults(func=core.cmd_task, task_command="upload")

    p = sub.add_parser("task")
    task_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="task_command", required=True)
    td = task_sub.add_parser("download"); td.add_argument("url"); td.add_argument("--out-dir", required=True); td.add_argument("--filename", default="download.bin"); td.add_argument("-o", "--output"); td.add_argument("--port", type=int, default=BRIDGE_PORT); td.add_argument("--timeout", type=float, default=60.0); td.add_argument("--allow-direct", action="store_true"); td.set_defaults(func=core.cmd_task)
    tu = task_sub.add_parser("upload"); tu.add_argument("files", nargs="+"); tu.add_argument("--url", default=None); tu.add_argument("--target-id", default=None); tu.add_argument("--selector", default="input[type=file]"); tu.add_argument("--open-new", action="store_true"); tu.add_argument("--port", type=int, default=BRIDGE_PORT); tu.add_argument("--timeout", type=float, default=15.0); tu.set_defaults(func=core.cmd_task)
    tp = task_sub.add_parser("open-observe"); tp.add_argument("url", nargs="?"); tp.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all"); tp.add_argument("--port", type=int, default=BRIDGE_PORT); tp.add_argument("--limit", type=int, default=30); tp.add_argument("--timeout", type=float, default=10.0); tp.set_defaults(func=core.cmd_task)
    tp = task_sub.add_parser("extract"); tp.add_argument("url", nargs="?"); tp.add_argument("--mode", choices=["text", "links", "images", "tables", "json", "adapter", "article"], default="text"); tp.add_argument("--goal", default=None); tp.add_argument("--out-dir", default=None); tp.add_argument("--port", type=int, default=BRIDGE_PORT); tp.add_argument("--limit", type=int, default=30); tp.add_argument("--timeout", type=float, default=10.0); tp.set_defaults(func=core.cmd_task)

    p = sub.add_parser("observe"); p.add_argument("--url", default=None); p.add_argument("--target-id", default=None); p.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--limit", type=int, default=30); p.add_argument("--offset", type=int, default=0); p.add_argument("--since", type=int, default=0); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("act"); p.add_argument("--action", default=None); p.add_argument("--ref", default=None); p.add_argument("--value", default=None); p.add_argument("--monitor", action="store_true"); p.add_argument("positional_action", nargs="?"); p.set_defaults(func=core.cmd_act)
    p = sub.add_parser("open-and-scan"); p.add_argument("url"); p.add_argument("--mode", choices=["all", "refs", "ax-tree", "article", "text", "links"], default="all"); p.add_argument("--engine", choices=["chrome", "camofox"], default="chrome"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--limit", type=int, default=30); p.add_argument("--offset", type=int, default=0); p.add_argument("--since", type=int, default=0); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("page-fetch"); p.add_argument("fetch_url"); p.add_argument("--url", dest="page_url", default=None); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=20.0); p.add_argument("--max-chars", type=int, default=20000); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("wait-page"); p.add_argument("--url", default=None); p.add_argument("--target-id", default=None); p.add_argument("--until", choices=["load", "selector", "text", "network-idle"], default="load"); p.add_argument("--value", default=None); p.add_argument("--timeout", type=float, default=20.0); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_wait_page)

    p = sub.add_parser("site")
    site_sub = p.add_subparsers(dest="site_command", required=True)
    sg = site_sub.add_parser("guide"); sg.add_argument("domain"); sg.set_defaults(func=core.cmd_site)

    p = sub.add_parser("live")
    live_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="live_command", required=True)
    lp = live_sub.add_parser("start"); lp.add_argument("--port", type=int, default=LIVE_PORT); lp.set_defaults(func=core.cmd_live)
    lp = live_sub.add_parser("sessions"); lp.add_argument("--port", type=int, default=LIVE_PORT); lp.set_defaults(func=core.cmd_live)
    lp = live_sub.add_parser("cookies"); lp.add_argument("--domain", default=None); lp.add_argument("--limit", type=int, default=300); lp.add_argument("--port", type=int, default=LIVE_PORT); lp.set_defaults(func=core.cmd_live)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    compact = "--compact" in argv
    cleaned = [a for a in argv if a != "--compact"]
    command = next((a for a in cleaned if not a.startswith("-")), None)
    if command is None and any(a in {"-h", "--help"} for a in cleaned):
        parser = build_parser()
        parser.print_help()
        return 0
    if command is None:
        return fail("args", "missing command", error_class="missing_command", recovery=f"{TOOL_NAME} schema --compact", compact=compact, exit_code=2)
    if command in RETIRED_COMMANDS:
        return _retired_command(cleaned, compact=compact)
    if command not in NEW_COMMANDS:
        return fail("args", f"unknown command: {command}", error_class="unknown_command", recovery=f"{TOOL_NAME} schema --compact", compact=compact, exit_code=2)
    parser = build_parser()
    args = parser.parse_args(cleaned)
    args.compact = compact or bool(getattr(args, "compact", False))
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        return fail(getattr(args, "command", "unknown"), str(exc), compact=args.compact)


if __name__ == "__main__":
    raise SystemExit(main())
