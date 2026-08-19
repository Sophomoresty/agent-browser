"""CLI handlers for instance lifecycle commands."""

from __future__ import annotations

import argparse

from agent_browser import instances
from agent_browser.envelope import emit, make


def cmd_instance_up(args: argparse.Namespace) -> int:
    result = instances.instance_up(
        name=args.name,
        proxy=getattr(args, "proxy", None),
        visible=not bool(getattr(args, "hidden", False)),
        stealth=bool(getattr(args, "stealth", False)),
    )
    msg = f"instance '{args.name}' started (port {result.get('port')})" if result.get("ok") else result.get("error", "failed")
    return emit(make(result.get("ok", False), "instance-up", msg, data=result), compact=args.compact)


def cmd_instance_down(args: argparse.Namespace) -> int:
    result = instances.instance_down(name=args.name)
    msg = f"instance '{args.name}' stopped" if result.get("ok") else result.get("error", "failed")
    return emit(make(result.get("ok", False), "instance-down", msg, data=result), compact=args.compact)


def cmd_instance_list(args: argparse.Namespace) -> int:
    result = instances.instance_list()
    count = result.get("count", 0)
    msg = f"{count} instance(s)" if result.get("ok") else "failed"
    return emit(make(result.get("ok", False), "instance-list", msg, data=result), compact=args.compact)
