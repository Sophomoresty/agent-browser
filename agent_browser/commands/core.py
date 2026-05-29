from __future__ import annotations

from agent_browser.commands.bridge_cmds import (
    cmd_bridge_health,
    cmd_bridge_up,
    cmd_browser_cdp_command,
    cmd_chrome_visibility,
)
from agent_browser.commands.correlate import cmd_correlate
from agent_browser.commands.engine import cmd_engine
from agent_browser.commands.interaction import cmd_act, cmd_observe, cmd_wait_page
from agent_browser.commands.live_cmds import cmd_live
from agent_browser.commands.network import cmd_network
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
from agent_browser.commands.site import cmd_site
from agent_browser.commands.storage import cmd_storage_find
from agent_browser.commands.tabs import cmd_close_tab, cmd_list_tabs, cmd_open_tab, cmd_tabs_cleanup, cmd_target
from agent_browser.commands.tasks import cmd_cookie_sync, cmd_download, cmd_task

__all__ = [
    "cmd_act",
    "cmd_audit",
    "cmd_bridge_health",
    "cmd_bridge_state",
    "cmd_bridge_up",
    "cmd_browser_cdp_command",
    "cmd_chrome_state",
    "cmd_chrome_visibility",
    "cmd_close_tab",
    "cmd_cookie_sync",
    "cmd_correlate",
    "cmd_doctor",
    "cmd_download",
    "cmd_engine",
    "cmd_extension_path",
    "cmd_list_tabs",
    "cmd_live",
    "cmd_network",
    "cmd_observe",
    "cmd_open_tab",
    "cmd_schema",
    "cmd_schema_list",
    "cmd_self_test",
    "cmd_site",
    "cmd_storage_find",
    "cmd_tabs_cleanup",
    "cmd_target",
    "cmd_task",
    "cmd_usage_audit",
    "cmd_wait_page",
]
