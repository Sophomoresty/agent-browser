from __future__ import annotations

import argparse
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
    TOOL_NAME,
    VERSION,
)
from agent_browser.envelope import emit, fail, make


def cmd_schema_list() -> list[str]:
    from agent_browser.parser import command_surface

    return command_surface()[0]


def _describe(topic: list[str]) -> int:
    """Derive JSON command details from the parser, with no page or session access."""
    from agent_browser.parser import build_parser, subcommands

    parser = build_parser()
    for word in topic:
        child = subcommands(parser).get(word)
        if child is None:
            return fail(
                "schema",
                "unknown command path",
                error_class="unknown_command",
                recovery=f"{TOOL_NAME} schema",
                exit_code=2,
            )
        parser = child

    data: dict = {"command": " ".join(topic)}
    children = subcommands(parser)
    if children:
        data["commands"] = list(children)
    params = []
    for action in parser._actions:
        if action.help == argparse.SUPPRESS or isinstance(action, (argparse._SubParsersAction, argparse._HelpAction)):
            continue
        item: dict = {"name": action.option_strings[0] if action.option_strings else action.dest}
        if len(action.option_strings) > 1:
            item["aliases"] = action.option_strings[1:]
        if action.required:
            item["required"] = True
        if action.nargs == 0:
            item["flag"] = True
        if action.choices:
            item["choices"] = list(action.choices)
        if action.help:
            item["help"] = action.help
        params.append(item)
    if params:
        data["parameters"] = params
    if parser._mutually_exclusive_groups:
        data["exclusive"] = [
            {"options": [a.option_strings[0] for a in group._group_actions], "required": bool(group.required)}
            for group in parser._mutually_exclusive_groups
        ]
    from agent_browser.parser import USER_COMMANDS

    if topic[0] in USER_COMMANDS:
        from agent_browser.web_facade import user_schema

        data["user"] = user_schema(topic[0])
    if topic == ["do"]:
        from agent_browser.facade_do import KNOWN_ACTIONS

        data["actions"] = list(KNOWN_ACTIONS)
    return emit(make(True, "schema", parser.prog, data=data))


def cmd_schema(args: argparse.Namespace) -> int:
    from agent_browser.context_store import DEFAULT_TTL
    from agent_browser.parser import USER_COMMANDS, command_surface

    if getattr(args, "topic", None):
        return _describe(args.topic)
    commands, aliases = command_surface()
    data = {
        "cli": TOOL_NAME,
        "commands": commands,
        "aliases": aliases,
        "schema": "ab.envelope.v1",
        "version": VERSION,
        "sessionId": SESSION_ID,
        "mcpRuntimeUsed": False,
        "legacyRuntime": "removed",
        "removedCommands": ["page-fetch", "snapshot", "execute-js", "start", "_serve"],
        "details": "br schema <command> [subcommand]",
        "maxOwnedTabs": MAX_OWNED_TABS,
        "userChrome": {
            "transport": "agent-browser-user-chrome",
            "target": "System Google Chrome, the user's own browser and already open tabs",
            "discovery": "br --user doctor",
            "windowCheck": "br doctor --user --windows",
            "native": {
                "platform": "macOS",
                "setup": "br setup --native",
                "discover": "br doctor --user --native",
                "tabs": "br tabs --user --native --window WINDOW_ID",
                "focus": "br go URL --user --native --window WINDOW_ID --tab TAB_ID --active",
                "open": "br go URL --user --native --window WINDOW_ID --new-tab",
                "scope": "Regular windows only. Verify the foreground in a desktop client. No DOM, leases or profile IDs.",
            },
            "connect": "br setup --connect WINDOW_ID",
            "connectAll": "br setup --connect all",
            "desktopInstall": "br setup --connect WINDOW_ID --desktop",
            "desktopInstallAll": "br setup --connect all --desktop",
            "profile": "--profile ID (required if ambiguous)",
            "tabGroups": {
                "option": "--task",
                "mcp": "browser_open.taskName",
                "instruction": "Choose a short, non-sensitive name from the user's goal. Reuse it for all pages of the task.",
                "maxLength": 32,
                "scope": "Extension 3.2+. Same profile, window, session and task. Release scope remains the session.",
            },
            "lease": "go URL [--tab ID] -> look/do --tab ID -> release --tab ID",
            "cleanup": {
                "finish": "br release --user --profile PROFILE --all",
                "verify": "br tabs --user --profile PROFILE",
                "keep": "br release --user --profile PROFILE --tab ID --keep",
                "scope": "Extension 3.1+: current session and profile. Only untouched background tabs it created close.",
                "idleSeconds": 600,
            },
            "scope": "explicit --user, same session, profile and tab. No managed fallback",
            "commands": sorted(USER_COMMANDS),
        },
        "targetLifecycle": {
            "leaseApi": ["target current", "target adopt"],
            "state": "SQLite WAL",
            "primary": "one stable tab per session, port and context",
            "isolation": {
                "sharedLogin": "go URL [--new-tab]",
                "temporary": "go URL --context new",
                "sameContext": "go URL --context ID [--new-tab]",
                "existingPage": "use --tab ID for every page action, including task download",
                "persistentProfile": "instance-list, reuse a suitable --label, otherwise instance-up",
                "release": "close-tab on the last page, session close-context ID, or idle expiry",
                "idleSeconds": DEFAULT_TTL,
            },
            "secondary": "new tab, same-scope opener, or page inside this session's disposable context",
            "background": "use go URL --new-tab for known links; only a dedicated --headless instance prevents site popups",
            "crossSessionFallback": False,
            "legacyTabs": "adopt borrows a shared tab; session destroy releases it without closing",
            "namedInstances": {
                "finish": "After releasing your pages and contexts, stop an unused instance you created with br instance-down --name NAME",
                "verify": "br instance-list",
                "macOS": "Exit after the last lease and page are gone, idle 60s by default. Profiles stay on disk.",
            },
            "observation": "go --limit N, look --tab ID [-s CSS] [--diff] [--limit N]. Repeat scope and limit for deltas",
            "content": "look --text [-s CSS] [--limit chars] reads visible text without replacing refs",
            "actions": "do uses @e IDs from the latest snapshot. Refresh on stale_ref. AX @a rows are read-only",
            "status": "tabs / target current / session current do not renew context idle time",
        },
    }
    return emit(make(True, "schema", "agent-browser command schema", data=data))


def cmd_doctor(args: argparse.Namespace) -> int:
    from agent_browser import bridge_extension, state_db

    ext = bridge_extension.extension_status(CHROME_PORT)
    devtools = bool(cdp.version(BRIDGE_PORT))
    launch = (
        bridge.chrome_launch_diagnostics(CHROME_PORT) if devtools else {"ok": False, "error": "devtools unreachable"}
    )
    launch_ready = bool(launch.get("agentReady", launch.get("ok"))) if devtools else False
    database = state_db.database_info(readonly=True)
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
        "launch": {
            k: launch[k]
            for k in ("ok", "agentReady", "port", "missingAgentFlags", "visibleMode", "headless")
            if k in launch
        },
        "maxOwnedTabs": MAX_OWNED_TABS,
        "stateDatabase": database,
    }
    ok = (
        devtools
        and bool(ext.get("ok"))
        and launch_ready
        and (database.get("initialized") is False or database.get("integrity") == "ok")
    )
    recovery = "br bridge-up --force-restart" if devtools and launch.get("ok") and not launch_ready else "br bridge-up"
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
            failure=failure,
        ),
    )


def cmd_self_test(args: argparse.Namespace) -> int:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as package_version

    from agent_browser import state_db

    database = state_db.database_info(readonly=True)
    source_pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        installed_version = package_version("agent-browser-cli")
    except PackageNotFoundError:
        installed_version = None
    from agent_browser.parser import build_parser, subcommands

    registered = subcommands(build_parser())
    target = subcommands(registered["target"]) if "target" in registered else {}
    schema = set(cmd_schema_list())
    checks = [
        {"name": "state_dir", "ok": not STATE_DIR.exists() or STATE_DIR.is_dir()},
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
            "ok": database.get("initialized") is False
            or (database.get("integrity") == "ok" and database.get("journalMode") == "wal"),
            "detail": database,
        },
        {
            "name": "non_default_session_identity",
            "ok": bool(SESSION_ID) and SESSION_ID != "default",
            "sessionId": SESSION_ID,
        },
        {
            "name": "page_handlers_registered",
            "ok": all(
                name in registered and callable(registered[name].get_default("func"))
                for name in ("go", "look", "do", "eval", "fetch", "wait", "release")
            ),
        },
        {
            "name": "target_handlers_registered",
            "ok": all(
                f"target {name}" in schema and name in target and callable(target[name].get_default("func"))
                for name in ("current", "adopt")
            ),
        },
    ]
    ok = all(c["ok"] for c in checks)
    return emit(
        make(
            ok,
            "self-test",
            f"{sum(c['ok'] for c in checks)}/{len(checks)} checks passed",
            data={"checks": checks},
            failure=None
            if ok
            else {"error_class": "self_test_failed", "symptoms": [c["name"] for c in checks if not c["ok"]]},
        ),
    )


def cmd_version(args: argparse.Namespace) -> int:
    return emit(make(True, "version", f"{TOOL_NAME} {VERSION}", data={"version": VERSION}))
