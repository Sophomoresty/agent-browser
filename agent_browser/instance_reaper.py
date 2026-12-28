"""Reconcile named macOS Chrome instances until the last one exits."""

from __future__ import annotations

import sqlite3
import subprocess
import time

from . import bridge_reaper, cdp, context_store, instances
from .target_lifecycle import gc_orphan_leases


def _ready_to_stop(port: int) -> bool:
    # Background extension workers and browser UI targets are not windows. Never
    # stop a browser that still has an unleased page, e.g. a user-opened tab.
    rows = cdp.tab_snapshot(port)
    background = {"service_worker", "background_page", "shared_worker", "worker", "browser_ui"}
    return rows is not None and all(row.get("type") in background for row in rows)


def _sweep(entries: dict, name: str, since: float | None, info: dict | None) -> float | None:
    """Called under both the registry lock and the exclusive per-port command lock."""
    entry = entries[name]
    port = entry["port"]
    if info is None:
        # A manual Quit can remove the listener before the process disappears.
        # Never signal an unreachable browser, even if the port was ours before.
        launch = instances.bridge.chrome_launch_diagnostics(port)
        if launch.get("error") == "managed Chrome process not found" and cdp.version(port) is None:
            instances._forget_closed_pages(port)
            del entries[name]
            instances.save_instances(entries)
        return None
    if bridge_reaper._has_leases(port, port):
        context_store.reconcile_browser(port, current_id=entry["browser_id"])
        result = gc_orphan_leases(port, owner=None)
        if not result["ok"] or bridge_reaper._has_leases(port, port):
            return None
        since = None
    if not _ready_to_stop(port):
        return None

    # A new instance starts its clock at publication. An existing one starts it
    # only after the last page, pending context or protected lease disappears.
    now = time.time()
    stamp = bridge_reaper._marker(port).stat().st_mtime
    since = max(now if since is None else since, stamp)
    # A later launch may use a different timeout from the shared worker's parent.
    if now - since < entry.get("idle_shutdown_sec", bridge_reaper.idle_seconds()):
        return since
    if not instances._matches_instance(entry, port, cdp.version(port)):
        return None
    if bridge_reaper._has_leases(port, port) or not _ready_to_stop(port):
        return None
    result = instances._stop_registered(entries, name)
    return None if result["ok"] else now


@instances._registry_write
def _tick(lock_fd: int, clocks: dict[tuple[int, str], float | None]) -> bool:
    import fcntl

    entries = instances.load_instances()
    keys = set()
    for name, entry in list(entries.items()):
        port, browser_id = entry.get("port"), entry.get("browser_id")
        if (
            type(port) is not int
            or port < instances.INSTANCE_PORT_BASE
            or not isinstance(browser_id, str)
            or not browser_id
        ):
            continue
        key = (port, browser_id)
        try:
            with bridge_reaper.command_guard(port, exclusive=True):
                info = cdp.version(port)
                if info is not None and not instances._matches_instance(entry, port, info):
                    # Another process took the port. Neither touch its pages
                    # nor make the watcher live for the lifetime of that process.
                    continue
                clocks[key] = _sweep(entries, name, clocks.get(key, 0.0), info)
        except BlockingIOError:
            # An in-flight command owns this port. Other instances can still retire.
            pass
        except (OSError, sqlite3.Error, ValueError, subprocess.SubprocessError):
            clocks[key] = None
        if name in entries:
            keys.add(key)
    for key in clocks.keys() - keys:
        del clocks[key]
    if not keys:
        # Release while publication is serialized. A concurrent instance-up will
        # see either a worker that is going to inspect it, or an unlocked file.
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        return False
    return True


def run(lock_fd: int) -> None:
    clocks: dict[tuple[int, str], float | None] = {}
    while instances.INSTANCES_FILE.parent.is_dir():
        try:
            if not _tick(lock_fd, clocks):
                return
        except (OSError, ValueError):
            # A failed registry read never authorizes stopping Chrome.
            if not instances.INSTANCES_FILE.exists():
                return
        time.sleep(bridge_reaper.POLL)
