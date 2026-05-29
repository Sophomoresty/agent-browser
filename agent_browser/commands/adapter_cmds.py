"""Adapter CLI commands — list, run, test, info, generate."""

from __future__ import annotations

import argparse
from typing import Any

from agent_browser.adapters.registry import get_registry
from agent_browser.envelope import emit, make


def cmd_adapter(args: argparse.Namespace) -> int:
    sub = getattr(args, "adapter_sub", None)
    if sub == "list":
        return _adapter_list(args)
    elif sub == "run":
        return _adapter_run(args)
    elif sub == "test":
        return _adapter_test(args)
    elif sub == "info":
        return _adapter_info(args)
    elif sub == "generate":
        return _adapter_generate(args)
    return emit(make(False, "adapter", "unknown subcommand"), compact=args.compact)


def _adapter_list(args: argparse.Namespace) -> int:
    registry = get_registry()
    adapters = registry.list_all()
    tier_filter = getattr(args, "tier", None)
    if tier_filter:
        adapters = [a for a in adapters if a["tier"] == tier_filter]
    data = {"adapters": adapters, "count": len(adapters)}
    return emit(make(True, "adapter.list", f"{len(adapters)} adapters", data=data), compact=args.compact)


def _adapter_run(args: argparse.Namespace) -> int:
    url = getattr(args, "url", "")
    action = getattr(args, "action", "extract")
    quality = getattr(args, "quality", None)
    output = getattr(args, "output", None)

    kwargs: dict[str, Any] = {}
    if quality:
        kwargs["quality"] = quality
    if output:
        kwargs["output"] = output

    registry = get_registry()
    result = registry.run(url, action, **kwargs)

    if not result.ok:
        from agent_browser.exitcodes import EX_UNAVAILABLE

        exit_code = result.exit_code or EX_UNAVAILABLE
        return (
            emit(make(False, "adapter.run", result.error or "failed", data=result.to_dict()), compact=args.compact)
            or exit_code
        )

    return emit(
        make(True, "adapter.run", "success", data=result.to_dict(), artifacts=result.artifacts), compact=args.compact
    )


def _adapter_test(args: argparse.Namespace) -> int:
    name = getattr(args, "name", "")
    registry = get_registry()

    if name == "--all" or getattr(args, "all", False):
        results = []
        for adapter_info in registry.list_all():
            r = registry.test_adapter(adapter_info["name"])
            results.append(r)
        passed = sum(1 for r in results if r.get("ok"))
        data = {"results": results, "passed": passed, "total": len(results)}
        return emit(make(True, "adapter.test", f"{passed}/{len(results)} passed", data=data), compact=args.compact)

    result = registry.test_adapter(name)
    return emit(
        make(result.get("ok", False), "adapter.test", f"{name}: {'ok' if result.get('ok') else 'failed'}", data=result),
        compact=args.compact,
    )


def _adapter_info(args: argparse.Namespace) -> int:
    name = getattr(args, "name", "")
    registry = get_registry()
    adapter_cls = registry.get(name)
    if not adapter_cls:
        return emit(make(False, "adapter.info", f"adapter '{name}' not found"), compact=args.compact)
    instance = adapter_cls()
    return emit(make(True, "adapter.info", name, data=instance.info()), compact=args.compact)


def _adapter_generate(args: argparse.Namespace) -> int:
    getattr(args, "url", "")
    return emit(
        make(False, "adapter.generate", "not yet implemented — use ab adapter run with generic adapters"),
        compact=args.compact,
    )


def register_adapter_parser(subparsers) -> None:
    ap = subparsers.add_parser("adapter")
    asp = ap.add_subparsers(dest="adapter_sub")

    lp = asp.add_parser("list")
    lp.add_argument("--tier", type=int, default=None)

    rp = asp.add_parser("run")
    rp.add_argument("url")
    rp.add_argument("action", nargs="?", default="extract")
    rp.add_argument("--quality", default=None)
    rp.add_argument("--output", "-o", default=None)

    tp = asp.add_parser("test")
    tp.add_argument("name", nargs="?", default="")
    tp.add_argument("--all", action="store_true")

    ip = asp.add_parser("info")
    ip.add_argument("name")

    gp = asp.add_parser("generate")
    gp.add_argument("url")

    for p in [ap, lp, rp, tp, ip, gp]:
        p.add_argument("--compact", action="store_true", default=True)
        p.add_argument("--port", type=int, default=19222)
        p.set_defaults(func=cmd_adapter)
