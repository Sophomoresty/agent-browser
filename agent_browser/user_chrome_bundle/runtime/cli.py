#!/usr/bin/env python3
"""A JSON tool runner for harnesses that have shell tools but no MCP support."""
import argparse
import json
import sys
from client import BrowserClient, bridge


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", help="tools, or a browser_* tool name")
    parser.add_argument("--args", default="{}", help="JSON object; '-' reads JSON from stdin")
    parser.add_argument("--session", help="Stable task ID; reuse it until browser_release")
    args = parser.parse_args()
    if args.tool == "tools":
        print(json.dumps(bridge.TOOLS, ensure_ascii=False))
        return
    if args.tool not in ("browser_profiles", "browser_tabs", "browser_status") and not args.session:
        parser.error("--session is required for tab operations; retain the same value across calls")
    try:
        arguments = json.loads(sys.stdin.read() if args.args == "-" else args.args)
        result = BrowserClient(args.session).call(args.tool, arguments)
    except (ValueError, OSError, bridge.BridgeError) as exc:
        print(json.dumps({"isError": True, "code": getattr(exc, "code", "INVALID_REQUEST"), "message": str(exc)}))
        raise SystemExit(1)
    print(json.dumps(result, ensure_ascii=False))
    if result.get("isError"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
