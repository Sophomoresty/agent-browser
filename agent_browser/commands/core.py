from __future__ import annotations

import os
import sys

from agent_browser.commands.schema import (
    cmd_doctor,
    cmd_schema,
    cmd_schema_list,
    cmd_self_test,
    cmd_version,
)
from agent_browser.commands.tabs import cmd_close_tab, cmd_list_tabs, cmd_open_tab, cmd_target
from agent_browser.config import BRIDGE_PORT
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.target_lifecycle import current_session_lease, matching_tab, target_ownership


def cmd_bridge_health(args):
    from agent_browser.commands.bridge_cmds import cmd_bridge_health as _impl

    return _impl(args)


def cmd_bridge_up(args):
    from agent_browser.commands.bridge_cmds import cmd_bridge_up as _impl

    return _impl(args)


def cmd_chrome_visibility(args):
    from agent_browser.commands.bridge_cmds import cmd_chrome_visibility as _impl

    return _impl(args)


def cmd_setup(args):
    from agent_browser.envelope import emit, fail, make
    from agent_browser.user_chrome_bundle.install import install

    target = getattr(args, "connect", None)
    desktop = getattr(args, "desktop", False)
    if desktop and target is None:
        return fail("args", "--desktop requires --connect", error_class="invalid_args", exit_code=2)
    if target is not None and sys.platform != "darwin":
        return fail("setup", "Chrome window setup requires macOS", error_class="unsupported_platform")
    try:
        result = install()
    except OSError as exc:
        return fail(
            "setup",
            "Cannot install the local Chrome bridge",
            error_class="install_failed",
            data={"cause": type(exc).__name__},
        )
    if target is not None:
        from agent_browser.user_chrome_windows import check_windows

        return check_windows({k: v for k, v in result.items() if k != "ok"}, connect=target, desktop=desktop)
    summary = "Agent Browser user Chrome bridge installed" if result["changed"] else "Agent Browser bridge unchanged"
    return emit(make(bool(result.get("ok")), "setup", summary, data=result))


def cmd_mcp(args):
    """Replace this short-lived CLI process with the stdio MCP bridge."""
    from agent_browser.user_chrome_bundle.install import BUNDLE_ROOT, user_chrome_home

    runtime = user_chrome_home() / "runtime/bridge.py"
    if not runtime.is_file():
        runtime = BUNDLE_ROOT / "runtime/bridge.py"
    os.execv(sys.executable, [sys.executable, str(runtime), "mcp"])


def cmd_browser_cdp_command(args):
    from agent_browser.commands.cdp_cmds import cmd_browser_cdp_command as _impl

    return _impl(args)


def cmd_live(args):
    from agent_browser.commands.live_cmds import cmd_live as _impl

    return _impl(args)


def cmd_task(args):
    from agent_browser.commands.tasks import cmd_task as _impl

    return _impl(args)


__all__ = [
    "cmd_bridge_health",
    "cmd_bridge_up",
    "cmd_chrome_visibility",
    "cmd_setup",
    "cmd_mcp",
    "cmd_browser_cdp_command",
    "cmd_live",
    "cmd_task",
    "cmd_doctor",
    "cmd_schema",
    "cmd_self_test",
    "cmd_version",
    "cmd_close_tab",
    "cmd_list_tabs",
    "cmd_open_tab",
    "cmd_target",
    "cmd_schema_list",
    "_resolve_target_id",
]


def _resolve_target_id(args) -> str:
    port = int(getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT)
    target_id = getattr(args, "target_id", None)
    if target_id:
        ownership = target_ownership(str(target_id), session_owner_str(), port)
        return str(target_id) if ownership.get("ok") else ""
    tab = matching_tab(port, getattr(args, "target", "") or "", owner=session_owner_str())
    if tab and tab.get("id"):
        return str(tab["id"])
    lease = current_session_lease(port)
    return str(lease.get("targetId") or "") if lease else ""
