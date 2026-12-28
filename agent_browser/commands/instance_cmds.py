"""CLI handlers for instance lifecycle commands."""

from __future__ import annotations

import argparse
import shlex

from agent_browser import instances
from agent_browser.envelope import emit, make


def cmd_instance_up(args: argparse.Namespace) -> int:
    visible = not bool(getattr(args, "hidden", False))
    result = instances.instance_up(
        name=args.name,
        proxy=getattr(args, "proxy", None),
        visible=visible,
        headless=bool(getattr(args, "headless", False)),
        stealth=bool(getattr(args, "stealth", False)),
    )
    if result.get("ok"):
        result["cleanup"] = {
            "when": "After releasing task pages and contexts, if no other session or manual page is using it",
            "command": shlex.join(["br", "instance-down", "--name", args.name]),
            "verify": "br instance-list",
            "profileRetained": True,
        }
    msg = (
        f"instance '{args.name}' started (port {result.get('port')})"
        if result.get("ok")
        else result.get("error", "failed")
    )
    return emit(make(result.get("ok", False), "instance-up", msg, data=result))


def cmd_instance_down(args: argparse.Namespace) -> int:
    result = instances.instance_down(name=args.name)
    msg = f"instance '{args.name}' stopped" if result.get("ok") else result.get("error", "failed")
    return emit(make(result.get("ok", False), "instance-down", msg, data=result))


def cmd_instance_list(args: argparse.Namespace) -> int:
    result = instances.instance_list()
    count = result.get("count", 0)
    alive = sum(1 for e in result.get("instances", []) if e.get("alive"))
    msg = f"{count} instance(s), {alive} alive" if result.get("ok") else "failed"
    return emit(make(result.get("ok", False), "instance-list", msg, data=result))


def cmd_instance_gc(args: argparse.Namespace) -> int:
    exclude = {x.strip() for x in (getattr(args, "exclude", "") or "").split(",") if x.strip()}
    result = instances.instance_gc(
        idle_minutes=float(getattr(args, "idle_min", 120.0)),
        dry_run=bool(getattr(args, "dry_run", False)),
        exclude=exclude,
    )
    stopped = result.get("stopped", [])
    verb = "would stop" if result.get("dryRun") else "stopped"
    msg = f"gc: {verb} {len(stopped)}, kept {len(result.get('kept', []))}, errors {len(result.get('errors', []))}"
    return emit(make(result.get("ok", False), "instance-gc", msg, data=result))
