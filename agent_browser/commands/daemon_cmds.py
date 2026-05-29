"""Daemon commands: start, stop, status."""

from __future__ import annotations

import argparse

from agent_browser.daemon import daemon_status, start_daemon, stop_daemon
from agent_browser.envelope import emit, make


def cmd_daemon(args: argparse.Namespace) -> int:
    cmd = getattr(args, "daemon_command", "")

    if cmd == "start":
        result = start_daemon()
        return emit(
            make(result.get("ok", False), "daemon", f"daemon {result.get('status', 'unknown')}", data=result),
            compact=args.compact,
        )

    if cmd == "stop":
        result = stop_daemon()
        return emit(
            make(result.get("ok", False), "daemon", f"daemon {result.get('status', 'unknown')}", data=result),
            compact=args.compact,
        )

    if cmd == "status":
        status = daemon_status()
        return emit(
            make(True, "daemon", f"daemon {'running' if status['running'] else 'stopped'}", data=status),
            compact=args.compact,
        )

    return emit(make(False, "daemon", f"unknown daemon command: {cmd}"), compact=args.compact)
