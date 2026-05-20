from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import sys
from pathlib import Path

from .commands import core
from .config import BRIDGE_PORT, CHROME_PORT, LIVE_PORT, TOOL_NAME
from .envelope import fail

NEW_COMMANDS = {
    "doctor", "schema", "self-test", "audit", "bridge-up", "bridge-health", "cookie-sync", "help",
    "browser-cdp-command", "tabs-cleanup", "browser-hygiene", "download", "upload", "task", "observe",
    "act", "open-and-scan", "page-fetch", "wait-page", "sync-user-session", "live",
    "bridge-state", "chrome-state", "extension-path", "ext-path",
    "list-tabs", "tabs", "open-new-tab", "new-tab", "scan-page", "scan", "close-tab",
}

COMPAT_COMMANDS = {
    "start", "stop", "restart", "status", "logs", "wait-tabs",
    "switch-tab", "open-url", "open",
    "execute-js", "js", "cdp-command", "cdp-batch", "get-cookies", "cookies",
    "list-extensions", "capture-page-screenshot", "screenshot", "site", "fetch",
    "network", "console", "errors", "trace", "snapshot", "click", "hover", "check",
    "uncheck", "fill", "type", "select", "get", "press", "scroll", "wait", "back",
    "forward", "refresh", "guide", "discourse-extract", "bind", "unbind",
    "bindings", "print-to-pdf", "_serve",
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


def compat_main(argv: list[str]) -> int:
    path = Path(__file__).resolve().parent.parent / "agent_browser_cli.py"
    spec = importlib.util.spec_from_file_location("agent_browser_runtime_cli", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load agent browser compatibility runtime from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    old = sys.argv[:]
    err = io.StringIO()
    compact = "--compact" in argv
    try:
        sys.argv = [old[0], *argv]
        try:
            with contextlib.redirect_stderr(err):
                return int(mod.main() or 0)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            if code == 0:
                return 0
            message = (err.getvalue().strip() or f"compat command exited with code {code}").splitlines()[-1]
            return fail("args", message, error_class="invalid_args", recovery=f"{TOOL_NAME} schema --compact", data={"stderr": err.getvalue()[-1200:]}, compact=compact, exit_code=code)
    finally:
        sys.argv = old


def _add_cleanup_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--execute", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--include-unowned", action="store_true")
    p.add_argument("--url-pattern", default="")
    p.add_argument("--port", type=int, default=BRIDGE_PORT)
    p.add_argument("--include-blank", dest="include_blank", action="store_true", default=True)
    p.add_argument("--no-include-blank", dest="include_blank", action="store_false")
    p.add_argument("--include-duplicates", dest="include_duplicates", action="store_true", default=True)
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
    p = sub.add_parser("audit"); p.set_defaults(func=core.cmd_audit)

    p = sub.add_parser("bridge-up"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--chrome-port", type=int, default=CHROME_PORT); p.add_argument("--live-port", type=int, default=LIVE_PORT); p.add_argument("--force-restart", action="store_true"); p.set_defaults(func=core.cmd_bridge_up)
    p = sub.add_parser("bridge-health"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--live-port", type=int, default=LIVE_PORT); p.set_defaults(func=core.cmd_bridge_health)
    p = sub.add_parser("bridge-state"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_bridge_state)
    p = sub.add_parser("chrome-state"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_chrome_state)
    p = sub.add_parser("extension-path", aliases=["ext-path"]); p.add_argument("--windows", action="store_true"); p.set_defaults(func=core.cmd_extension_path)
    p = sub.add_parser("browser-cdp-command"); p.add_argument("method"); p.add_argument("--params-json", default="{}"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_browser_cdp_command)
    p = sub.add_parser("list-tabs", aliases=["tabs"]); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_list_tabs)
    p = sub.add_parser("open-new-tab", aliases=["new-tab"]); p.add_argument("url"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_open_tab)
    p = sub.add_parser("scan-page", aliases=["scan"]); p.add_argument("--mode", choices=["all", "refs", "text", "links"], default="all"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--limit", type=int, default=30); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("close-tab"); p.add_argument("target_id"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_close_tab)

    p = sub.add_parser("tabs-cleanup"); _add_cleanup_args(p); p.set_defaults(func=core.cmd_tabs_cleanup)
    p = sub.add_parser("browser-hygiene"); p.add_argument("--phase", choices=["pre", "post"], default="pre"); _add_cleanup_args(p); p.set_defaults(func=core.cmd_tabs_cleanup)

    for name in ("cookie-sync", "sync-user-session"):
        p = sub.add_parser(name); p.add_argument("--domain", "--sync-domain", dest="domain", default=None); p.add_argument("--limit", type=int, default=5000); p.add_argument("--execute", action="store_true"); p.add_argument("--dry-run", action="store_true"); p.add_argument("--all", "--all-profiles", dest="all_profiles", action="store_true"); p.add_argument("--source", choices=["auto", "live", "sqlite"], default="auto"); p.add_argument("--live-port", type=int, default=LIVE_PORT); p.set_defaults(func=core.cmd_cookie_sync)

    p = sub.add_parser("download"); p.add_argument("url"); p.add_argument("-o", "--output"); p.add_argument("--filename"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=60.0); p.add_argument("--allow-direct", action="store_true"); p.set_defaults(func=core.cmd_download)
    p = sub.add_parser("upload"); p.add_argument("files", nargs="+"); p.add_argument("--url", default=None); p.add_argument("--target-id", default=None); p.add_argument("--selector", default="input[type=file]"); p.add_argument("--open-new", action="store_true"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=15.0); p.set_defaults(func=core.cmd_task, task_command="upload")

    p = sub.add_parser("task")
    task_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="task_command", required=True)
    td = task_sub.add_parser("download"); td.add_argument("url"); td.add_argument("--out-dir", required=True); td.add_argument("--filename", default="download.bin"); td.add_argument("-o", "--output"); td.add_argument("--port", type=int, default=BRIDGE_PORT); td.add_argument("--timeout", type=float, default=60.0); td.add_argument("--allow-direct", action="store_true"); td.set_defaults(func=core.cmd_task)
    tu = task_sub.add_parser("upload"); tu.add_argument("files", nargs="+"); tu.add_argument("--url", default=None); tu.add_argument("--target-id", default=None); tu.add_argument("--selector", default="input[type=file]"); tu.add_argument("--open-new", action="store_true"); tu.add_argument("--port", type=int, default=BRIDGE_PORT); tu.add_argument("--timeout", type=float, default=15.0); tu.set_defaults(func=core.cmd_task)
    tp = task_sub.add_parser("open-observe"); tp.add_argument("url", nargs="?"); tp.add_argument("--mode", choices=["all", "refs", "text", "links"], default="all"); tp.add_argument("--port", type=int, default=BRIDGE_PORT); tp.add_argument("--limit", type=int, default=30); tp.add_argument("--timeout", type=float, default=10.0); tp.set_defaults(func=core.cmd_task)
    tp = task_sub.add_parser("extract"); tp.add_argument("url", nargs="?"); tp.add_argument("--mode", choices=["text", "links", "images", "tables", "json", "adapter"], default="text"); tp.add_argument("--goal", default=None); tp.add_argument("--out-dir", default=None); tp.add_argument("--port", type=int, default=BRIDGE_PORT); tp.add_argument("--limit", type=int, default=30); tp.set_defaults(func=core.cmd_task)

    p = sub.add_parser("observe"); p.add_argument("--url", default=None); p.add_argument("--target-id", default=None); p.add_argument("--mode", choices=["all", "refs", "text", "links"], default="all"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--limit", type=int, default=30); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("act"); p.add_argument("--action", default=None); p.add_argument("--ref", default=None); p.add_argument("--value", default=None); p.add_argument("positional_action", nargs="?"); p.set_defaults(func=core.cmd_act)
    p = sub.add_parser("open-and-scan"); p.add_argument("url"); p.add_argument("--mode", choices=["all", "refs", "text", "links"], default="all"); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--limit", type=int, default=30); p.add_argument("--timeout", type=float, default=10.0); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("page-fetch"); p.add_argument("fetch_url"); p.add_argument("--url", dest="page_url", default=None); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.add_argument("--timeout", type=float, default=20.0); p.set_defaults(func=core.cmd_observe)
    p = sub.add_parser("wait-page"); p.add_argument("--url", default=None); p.add_argument("--target-id", default=None); p.add_argument("--until", choices=["load", "selector", "text", "network-idle"], default="load"); p.add_argument("--value", default=None); p.add_argument("--timeout", type=float, default=20.0); p.add_argument("--port", type=int, default=BRIDGE_PORT); p.set_defaults(func=core.cmd_wait_page)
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
    if command is None or command in {"-h", "--help"}:
        parser = build_parser()
        parser.print_help()
        return 0
    if command not in NEW_COMMANDS and command not in COMPAT_COMMANDS:
        return fail("args", f"unknown command: {command}", error_class="unknown_command", recovery=f"{TOOL_NAME} schema --compact", compact=compact, exit_code=2)
    if command not in NEW_COMMANDS:
        return compat_main(argv)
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
