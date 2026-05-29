from __future__ import annotations

import argparse

from agent_browser.envelope import emit, make


def cmd_site(args: argparse.Namespace) -> int:
    domain = getattr(args, "domain", "")
    data = {
        "domain": domain,
        "steps": [
            "agent-browser-cli cookie-sync --domain " + domain + " --dry-run --compact",
            "jsh cdp capture-current --filter api --compact",
            "jsh cdp audit <capture-dir> --compact",
            "jsh cdp replay build <capture-dir> --compact",
        ],
        "owner": "jsh for reverse depth; AB for browser state",
    }
    return emit(
        make(True, "site.guide", "site reverse guide", data=data, next_command=data["steps"][0]), compact=args.compact
    )
