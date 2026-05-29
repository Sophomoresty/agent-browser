from __future__ import annotations

import argparse

from agent_browser import live
from agent_browser.cookies import live_cookie_rows
from agent_browser.envelope import emit, make


def cmd_live(args: argparse.Namespace) -> int:
    if args.live_command == "start":
        result = live.start_live_bridge(args.port)
        return emit(
            make(
                bool(result.get("ok")),
                "live.start",
                "live bridge ready" if result.get("ok") else "live bridge failed",
                data=result,
            ),
            compact=args.compact,
        )
    if args.live_command == "sessions":
        result = live.live_sessions(args.port)
        return emit(
            make(
                bool(result.get("ok")),
                "live.sessions",
                "live sessions listed" if result.get("ok") else "live sessions unavailable",
                data=result,
            ),
            compact=args.compact,
        )
    if args.live_command == "cookies":
        result = live_cookie_rows(args.domain, port=args.port, limit=args.limit, include_values=False)
        summary = {k: v for k, v in result.items() if k != "cookies"}
        summary["cookie_names"] = [c.get("name") for c in result.get("cookies", [])[:50]]
        return emit(
            make(
                bool(result.get("ok")),
                "live.cookies",
                "live cookies listed" if result.get("ok") else "live cookies unavailable",
                data=summary,
            ),
            compact=args.compact,
        )
    raise RuntimeError(args.live_command)
