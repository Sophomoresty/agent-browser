"""Argument parser construction for agent-browser-cli (split out of cli.py to keep
each file within the single-file size budget). build_parser wires every subcommand."""

from __future__ import annotations

import argparse

from .commands import core
from .config import CHROME_PORT, FACADE_PORT, LIVE_PORT, TOOL_NAME
from .envelope import fail
from .retired import RETIRED_COMMANDS


class AgentJsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        fail(
            "args",
            str(message),
            error_class="invalid_args",
            recovery=f"{TOOL_NAME} schema",
            data={"usage": self.format_usage().strip()[:500]},
            exit_code=2,
        )
        raise SystemExit(2)


# Removed in the 2026-11 surface cut. Every entry reports a friendly pointer.
REMOVED_COMMANDS = {
    "audit": "doctor", "usage-audit": "doctor",
    "bridge-state": "bridge-health", "chrome-state": "bridge-health",
    "extension-path": "doctor", "ext-path": "doctor",
    "engine": "doctor",
    "network": "eval", "correlate": "eval",
    "open-and-scan": "go", "scan-page": "look", "scan": "look",
    "tabs-cleanup": "tabs", "browser-hygiene": "tabs",
    "storage-find": "eval", "cookie-sync": "tmwd-user-chrome skill",
    "sync-user-session": "tmwd-user-chrome skill", "cookie-setup": "tmwd-user-chrome skill",
    "download": "task download", "upload": "task upload",
    "batch": "run commands separately",
    "diff": "eval", "vault": "tmwd-user-chrome skill",
    "daemon": "not supported", "react": "look", "perf": "not supported",
    "vitals": "not supported", "inspect": "look",
    "hook": "not supported", "capture": "not supported",
    "target resolve": "target current", "target verify": "target current",
    "target release": "not supported", "target protect": "not supported",
    "target session-list": "session current", "target session-destroy": "session destroy",
    "session list": "session current", "session gc": "instance-gc",
    "proxy clear": "proxy set", "proxy rotate": "proxy set",
    "task upload": "not supported", "task open-observe": "go + look",
    "task extract": "eval",
}

def _removed_command(args: list[str]) -> int:
    command = next((a for a in args if not a.startswith("-")), "")
    replacement = REMOVED_COMMANDS.get(command, "schema")
    return fail(
        "args",
        f"command removed: {command}",
        error_class="command_removed",
        recovery=f"{TOOL_NAME} {replacement}",
        data={"command": command, "replacement": replacement},
        exit_code=2,
    )


def _retired_command(args: list[str]) -> int:
    command = next((a for a in args if not a.startswith("-")), "")
    recovery = RETIRED_COMMANDS.get(command, f"{TOOL_NAME} schema")
    return fail(
        "args",
        f"legacy command removed: {command}",
        error_class="legacy_command_removed",
        recovery=recovery,
        data={
            "command": command,
            "policy": "AB only runs native high-level commands.",
            "replacement": recovery,
        },
        exit_code=2,
    )


def subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    return next((a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)), {})


def command_surface() -> tuple[list[str], dict[str, list[str]]]:
    """Enumerate registered leaves, grouping aliases that share a parser."""
    commands, aliases = [], {}

    def visit(parser: argparse.ArgumentParser, prefix: str) -> None:
        children = subcommands(parser)
        if not children:
            commands.append(prefix)
            return
        seen = {}
        for word, child in children.items():
            path = f"{prefix} {word}".strip()
            if child in seen:
                aliases.setdefault(seen[child], []).append(path)
            else:
                seen[child] = path
                visit(child, path)

    visit(build_parser(), "")
    return commands, aliases


def build_parser() -> argparse.ArgumentParser:
    parser = AgentJsonArgumentParser(prog=TOOL_NAME, description="Agent-facing managed Chrome browser CLI")
    parser.add_argument("--session-id", default=None, help="Stable agent/thread session identity")
    parser.add_argument(
        "--max-output",
        type=int,
        default=0,
        help="Structurally bound JSON output to N characters",
    )
    parser.add_argument("--jq", default="", help="jq-like filter applied to JSON output")
    parser.add_argument("--content-boundaries", action="store_true", help="Wrap output in boundary markers")
    parser.add_argument("--allow-domains", default="", help="Comma-separated domain allowlist")

    # Shared subcommand parent: --label/--tab/--active are accepted on every subcommand.
    common = AgentJsonArgumentParser(add_help=False)
    common.add_argument("--session-id", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    # Output options work before or after the subcommand; an absent option never overrides the top-level value.
    common.add_argument("--max-output", type=int, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--jq", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--content-boundaries", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--allow-domains", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument(
        "--label",
        default=None,
        help="Route: omit = Agent Chrome CDP; instance name = that instance CDP; son/union = main Chrome live-bridge",
    )
    common.add_argument(
        "--tab",
        default=None,
        help="Pin an exact page id. Managed CDP requires an existing lease for this session and port.",
    )
    common.add_argument(
        "--active",
        action="store_true",
        default=False,
        help="With a live label, follow the user's currently active tab instead of the CLI's own last-opened tab.",
    )

    sub = parser.add_subparsers(parser_class=AgentJsonArgumentParser, dest="command", required=True)
    # Patch sub.add_parser to default-attach `common` so every sub inherits
    # these options without touching every call site.
    _orig_add = sub.add_parser

    def _add_with_common(name, *a, **kw):
        existing_parents = list(kw.pop("parents", []) or [])
        if common not in existing_parents:
            existing_parents.append(common)
        return _orig_add(name, *a, parents=existing_parents, **kw)

    sub.add_parser = _add_with_common # type: ignore[assignment]

    p = sub.add_parser("help")
    p.set_defaults(func=core.cmd_schema)
    p = sub.add_parser("version")
    p.set_defaults(func=core.cmd_version)
    p = sub.add_parser("schema")
    p.set_defaults(func=core.cmd_schema)
    p = sub.add_parser("doctor")
    p.set_defaults(func=core.cmd_doctor)
    p = sub.add_parser("self-test")
    p.set_defaults(func=core.cmd_self_test)
    p = sub.add_parser("bridge-up")
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.add_argument("--chrome-port", type=int, default=CHROME_PORT)
    p.add_argument("--live-port", type=int, default=LIVE_PORT)
    p.add_argument("--force-restart", action="store_true")
    visibility = p.add_mutually_exclusive_group()
    visibility.add_argument("--visible", action="store_true", help="Keep the browser visible (default)")
    visibility.add_argument("--hidden", action="store_true", help="Hide the window when explicitly requested")
    p.add_argument("--stealth", action="store_true")
    p.set_defaults(func=core.cmd_bridge_up)
    p = sub.add_parser("bridge-health")
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.add_argument("--live-port", type=int, default=LIVE_PORT)
    p.set_defaults(func=core.cmd_bridge_health)
    p = sub.add_parser("chrome-show")
    p.set_defaults(func=core.cmd_chrome_visibility)
    p = sub.add_parser("chrome-hide")
    p.set_defaults(func=core.cmd_chrome_visibility)
    p = sub.add_parser("browser-cdp-command")
    p.add_argument("method", help="CDP method, e.g. Storage.getCookies or Emulation.setFocusEmulationEnabled")
    p.add_argument("--params-json", default="{}", help="JSON object or a path to a JSON file")
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.add_argument("--timeout", type=float, default=10.0)
    p.set_defaults(func=core.cmd_browser_cdp_command)
    from agent_browser.commands.instance_cmds import (
        cmd_instance_down,
        cmd_instance_gc,
        cmd_instance_list,
        cmd_instance_up,
    )
    p = sub.add_parser("instance-up")
    p.add_argument("--name", required=True, help="Instance name (becomes the --label for routing)")
    p.add_argument("--proxy", default=None, help="Proxy URL (socks5://... or http://...). Each instance can use a different exit.")
    visibility = p.add_mutually_exclusive_group()
    visibility.add_argument("--visible", action="store_true", help="Keep the browser visible (default)")
    visibility.add_argument("--hidden", action="store_true", help="Hide the window when explicitly requested")
    p.add_argument("--stealth", action="store_true")
    visibility.add_argument("--headless", action="store_true", help="macOS: dedicated Chrome with no UI or handoff")
    p.set_defaults(func=cmd_instance_up)
    p = sub.add_parser("instance-down")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_instance_down)
    p = sub.add_parser("instance-list")
    p.set_defaults(func=cmd_instance_list)
    p = sub.add_parser("instance-gc")
    p.add_argument("--idle-min", type=float, default=120.0, help="Stop instances with no lease activity for this many minutes")
    p.add_argument("--dry-run", action="store_true", help="Report what would stop without stopping")
    p.add_argument("--exclude", default="", help="Comma-separated instance names to keep")
    p.set_defaults(func=cmd_instance_gc)

    p = sub.add_parser("list-tabs", aliases=["tabs"])
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=core.cmd_list_tabs)
    p = sub.add_parser("open-new-tab", aliases=["new-tab"])
    p.add_argument("url")
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=core.cmd_open_tab)
    p = sub.add_parser("close-tab")
    p.add_argument("target_id")
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=core.cmd_close_tab)
    p = sub.add_parser("target")
    target_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="target_command", required=True)
    tr = target_sub.add_parser("current")
    tr.add_argument("--port", type=int, default=FACADE_PORT)
    tr.set_defaults(func=core.cmd_target)
    tr = target_sub.add_parser("adopt")
    tr.add_argument("--target-id", required=True)
    tr.add_argument("--role", choices=["primary", "secondary"], default="secondary")
    tr.add_argument("--port", type=int, default=FACADE_PORT)
    tr.set_defaults(func=core.cmd_target)
    p = sub.add_parser("task")
    task_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="task_command", required=True)
    td = task_sub.add_parser("download")
    td.add_argument("url")
    td.add_argument("--tab", default=argparse.SUPPRESS, help="Fetch with this exact leased page and its credentials")
    td.add_argument("--label", default=argparse.SUPPRESS, help="Managed Chrome or a running named instance")
    destination = td.add_mutually_exclusive_group(required=True)
    destination.add_argument("--out-dir")
    destination.add_argument("-o", "--output")
    td.add_argument("--filename", help="Single filename for --out-dir, defaults to download.bin")
    td.add_argument("--port", type=int, default=FACADE_PORT)
    td.add_argument("--timeout", type=float, default=60.0)
    td.set_defaults(func=core.cmd_task)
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

    from agent_browser.commands.screenshot import cmd_screenshot

    p = sub.add_parser("screenshot")
    p.add_argument("--annotate", action="store_true", default=True)
    p.add_argument("--no-annotate", dest="annotate", action="store_false")
    p.add_argument("--full-page", action="store_true")
    p.add_argument("--output", "-o", default=None)
    p.add_argument("--url", default=None)
    p.add_argument("--target-id", default=None)
    p.add_argument("--inline", action="store_true", help="return PNG as a base64 data URI for one-step agent viewing")
    p.add_argument("--inline-max-bytes", type=int, default=1500000)
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.add_argument("--timeout", type=float, default=15.0)
    p.set_defaults(func=cmd_screenshot)

    from agent_browser.facade import cmd_do, cmd_eval, cmd_fetch, cmd_go, cmd_look, cmd_wait

    p = sub.add_parser("go")
    p.add_argument("url")
    p.add_argument("--do", default=None, dest="do")
    p.add_argument("--wait", default=None, dest="wait_for")
    p.add_argument("--new-tab", action="store_true", help="Open a secondary leased tab instead of reusing the session primary")
    p.add_argument("--limit", type=int, default=80, help="Maximum interactive refs to collect and return")
    p.add_argument("--context", help="new = disposable storage, ID = this session's context, default = shared profile")
    p.add_argument("--context-ttl", type=int, help="Idle seconds for --context new (default 1800)")
    p.add_argument("--reuse", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=cmd_go)
    p = sub.add_parser("look")
    p.add_argument("--selector", "-s", default="")
    p.add_argument("--depth", "-d", type=int, default=0)
    p.add_argument("--limit", type=int, default=80)
    p.add_argument("--all", action="store_true")
    p.add_argument("--simplified", action="store_true")
    p.add_argument("--a11y", action="store_true", help="Use accessibility tree for refs")
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=cmd_look)
    p = sub.add_parser("do")
    p.add_argument("ref", nargs="?", default=None)
    p.add_argument("action", nargs="?", default="click")
    p.add_argument("positional_value", nargs="?", default=None)
    p.add_argument("--value", default=None)
    p.add_argument("--wait", default=None, help="After the action, wait for @eN or a CSS selector to appear (max 10s)")
    p.add_argument("--frame", default=None, help="Run the action inside the iframe matched by this CSS selector")
    p.add_argument("--monitor", dest="monitor", action="store_true", default=True, help="Report DOM changes (default on)")
    p.add_argument("--no-monitor", dest="monitor", action="store_false", help="Skip DOM change monitoring")
    p.add_argument("--batch", default=None, help='JSON array of steps: [{"ref":"@e1","action":"fill","value":"x"},...]')
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=cmd_do)
    p = sub.add_parser("fetch")
    p.add_argument("url")
    p.add_argument("--max-chars", type=int, default=20000)
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=cmd_fetch)
    p = sub.add_parser("eval")
    p.add_argument("expression")
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--monitor", action="store_true", default=False, help="Report DOM changes the eval caused")
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=cmd_eval)
    p = sub.add_parser("wait")
    p.add_argument("condition")
    p.add_argument("--value", default=None)
    p.add_argument("--timeout", type=float, default=15.0)
    p.add_argument("--port", type=int, default=FACADE_PORT)
    p.set_defaults(func=cmd_wait)
    from agent_browser.web_facade import cmd_web

    p = sub.add_parser("web")
    web_sub = p.add_subparsers(parser_class=AgentJsonArgumentParser, dest="web_command", required=True)
    wo = web_sub.add_parser("open")
    wo.add_argument("url")
    wo.set_defaults(func=cmd_web)
    wr = web_sub.add_parser("read")
    wr.add_argument("--chars", type=int, default=2000)
    wr.set_defaults(func=cmd_web)
    wev = web_sub.add_parser("eval")
    wev.add_argument("expression")
    wev.set_defaults(func=cmd_web)
    wc = web_sub.add_parser("click")
    wc.add_argument("text")
    wc.add_argument("--tag", default=None)
    wc.add_argument("--trusted", action="store_true", help="Use the debugger click channel; on sensitive hosts only when explicitly asked")
    wc.set_defaults(func=cmd_web)
    wf = web_sub.add_parser("fill")
    wf.add_argument("match")
    wf.add_argument("value")
    wf.set_defaults(func=cmd_web)
    ws = web_sub.add_parser("shot")
    ws.add_argument("--out", default=None)
    ws.set_defaults(func=cmd_web)
    wst = web_sub.add_parser("state")
    wst.set_defaults(func=cmd_web)
    wrel = web_sub.add_parser("release")
    wrel.set_defaults(func=cmd_web)

    # Shared-Chrome session commands.
    def _cmd_session(args):
        from agent_browser.commands.tabs import cmd_session

        return cmd_session(args)

    sp = sub.add_parser("session")
    ss = sp.add_subparsers(parser_class=AgentJsonArgumentParser, dest="session_command", required=True)
    sc = ss.add_parser("current")
    sc.add_argument("--port", type=int, default=FACADE_PORT)
    sc.set_defaults(func=_cmd_session)
    cc = ss.add_parser("close-context", help="Dispose only this session's exact temporary context, including popups")
    cc.add_argument("context_id")
    cc.add_argument("--port", type=int, default=FACADE_PORT)
    cc.set_defaults(func=_cmd_session)
    sd = ss.add_parser("destroy")
    sd.add_argument("name")
    sd.add_argument("--force", action="store_true")
    sd.add_argument("--port", type=int, help="Refuse cleanup if the session spans another port")
    sd.set_defaults(func=_cmd_session)
    # v1.0: proxy commands
    def _cmd_proxy(args):
        from agent_browser import proxy as px
        from agent_browser.envelope import emit, make

        pc = getattr(args, "proxy_command", "")
        if pc == "set":
            r = px.set_proxy(args.url)
            return emit(make(bool(r.get("ok")), "proxy.set", r.get("proxy") or r.get("error") or "", data=r))
        elif pc == "get":
            p = px.get_proxy()
            return emit(make(True, "proxy.get", p or "none", data={"proxy": p}))
        elif pc == "clear":
            r = px.clear_proxy()
            return emit(make(True, "proxy.clear", "cleared", data=r))
        elif pc == "rotate":
            r = px.rotate_proxy()
            return emit(make(r.get("ok", False), "proxy.rotate", r.get("proxy", ""), data=r))
        return 0

    pp = sub.add_parser("proxy")
    ps = pp.add_subparsers(parser_class=AgentJsonArgumentParser, dest="proxy_command", required=True)
    pset = ps.add_parser("set")
    pset.add_argument("url")
    pset.set_defaults(func=_cmd_proxy)
    pget = ps.add_parser("get")
    pget.set_defaults(func=_cmd_proxy)
    return parser
