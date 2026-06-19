from __future__ import annotations

from agent_browser.commands.bridge_cmds import (
    cmd_bridge_health,
    cmd_bridge_up,
    cmd_browser_cdp_command,
    cmd_chrome_visibility,
)
from agent_browser.commands.correlate import cmd_correlate
from agent_browser.commands.engine import cmd_engine
from agent_browser.commands.live_cmds import cmd_live
from agent_browser.commands.network import cmd_network
from agent_browser.commands.page import cmd_scan
from agent_browser.commands.schema import (
    cmd_audit,
    cmd_bridge_state,
    cmd_chrome_state,
    cmd_doctor,
    cmd_extension_path,
    cmd_schema,
    cmd_schema_list,
    cmd_self_test,
    cmd_usage_audit,
)
from agent_browser.commands.storage import cmd_storage_find
from agent_browser.commands.tabs import cmd_close_tab, cmd_list_tabs, cmd_open_tab, cmd_tabs_cleanup, cmd_target
from agent_browser.commands.tasks import (
    cmd_cookie_setup,
    cmd_cookie_setup_status,
    cmd_cookie_sync,
    cmd_download,
    cmd_task,
)
from agent_browser.config import BRIDGE_PORT
from agent_browser.target_lifecycle import active_tab, matching_tab


def cmd_cookie_setup_dispatch(args):
    """Route `cookie-setup` to status or deploy depending on --status flag."""
    if getattr(args, "status", False):
        return cmd_cookie_setup_status(args)
    return cmd_cookie_setup(args)


__all__ = [
    "cmd_audit",
    "cmd_bridge_health",
    "cmd_bridge_state",
    "cmd_bridge_up",
    "cmd_browser_cdp_command",
    "cmd_chrome_state",
    "cmd_chrome_visibility",
    "cmd_close_tab",
    "cmd_cookie_setup",
    "cmd_cookie_setup_dispatch",
    "cmd_cookie_setup_status",
    "cmd_cookie_sync",
    "cmd_correlate",
    "cmd_doctor",
    "cmd_download",
    "cmd_engine",
    "cmd_extension_path",
    "cmd_list_tabs",
    "cmd_live",
    "cmd_network",
    "cmd_open_tab",
    "cmd_scan",
    "cmd_schema",
    "cmd_schema_list",
    "cmd_self_test",
    "cmd_storage_find",
    "cmd_tabs_cleanup",
    "cmd_target",
    "cmd_task",
    "cmd_usage_audit",
    "_resolve_target_id",
]


def _resolve_target_id(args) -> str:
    target_id = getattr(args, "target_id", None)
    if target_id:
        return str(target_id)
    port = int(getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT)
    tab = matching_tab(port, getattr(args, "target", "") or "")
    if tab and tab.get("id"):
        return str(tab["id"])
    tab = active_tab(port)
    return str(tab.get("id") or "") if tab else ""
