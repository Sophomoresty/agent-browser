from __future__ import annotations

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
    cmd_version,
)
from agent_browser.commands.tabs import cmd_close_tab, cmd_list_tabs, cmd_open_tab, cmd_tabs_cleanup, cmd_target
from agent_browser.config import BRIDGE_PORT
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.target_lifecycle import current_session_lease, matching_tab, target_ownership


def cmd_bridge_health(args):
    from agent_browser.commands.bridge_cmds import cmd_bridge_health as _impl
    return _impl(args)


def cmd_bridge_up(args):
    from agent_browser.commands.bridge_cmds import cmd_bridge_up as _impl
    return _impl(args)


def cmd_browser_cdp_command(args):
    from agent_browser.commands.bridge_cmds import cmd_browser_cdp_command as _impl
    return _impl(args)


def cmd_chrome_visibility(args):
    from agent_browser.commands.bridge_cmds import cmd_chrome_visibility as _impl
    return _impl(args)


def cmd_correlate(args):
    from agent_browser.commands.correlate import cmd_correlate as _impl
    return _impl(args)


def cmd_engine(args):
    from agent_browser.commands.engine import cmd_engine as _impl
    return _impl(args)


def cmd_live(args):
    from agent_browser.commands.live_cmds import cmd_live as _impl
    return _impl(args)


def cmd_network(args):
    from agent_browser.commands.network import cmd_network as _impl
    return _impl(args)


def cmd_storage_find(args):
    from agent_browser.commands.storage import cmd_storage_find as _impl
    return _impl(args)


def cmd_cookie_sync(args):
    from agent_browser.commands.tasks import cmd_cookie_sync as _impl
    return _impl(args)


def cmd_cookie_setup(args):
    from agent_browser.commands.tasks import cmd_cookie_setup as _impl
    return _impl(args)


def cmd_cookie_setup_status(args):
    from agent_browser.commands.tasks import cmd_cookie_setup_status as _impl
    return _impl(args)


def cmd_download(args):
    from agent_browser.commands.tasks import cmd_download as _impl
    return _impl(args)


def cmd_task(args):
    from agent_browser.commands.tasks import cmd_task as _impl
    return _impl(args)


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
    "cmd_version",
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
