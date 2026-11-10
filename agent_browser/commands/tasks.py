from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
from pathlib import Path

from agent_browser import bridge, cdp
from agent_browser import live as live_bridge
from agent_browser.commands.page import extract_from_snapshot, page_snapshot, select_tab, wait_ready
from agent_browser.config import (
    BRIDGE_PORT,
    CHROME_PORT,
    HOME,
    IS_DARWIN,
    LIVE_PORT,
    PACKAGE_EXTENSION_DIR,
    WINDOWS_HOME,
)
from agent_browser.downloads import browser_download, default_output
from agent_browser.envelope import emit, make

IGNORED_AUTH_COOKIE_NAMES = {
    "__stripe_mid",
    "__stripe_sid",
    "_ga",
    "_ga_*",
    "_gid",
    "_gcl_au",
    "_cfuvid",
    "cf_clearance",
    "g_state",
}


def cmd_download(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser() if args.output else default_output(args.filename)
    result = browser_download(
        args.url, output, port=args.port, timeout=args.timeout, allow_direct=bool(getattr(args, "allow_direct", False))
    )
    phase = getattr(args, "phase", "download")
    return emit(
        make(
            bool(result.get("ok")),
            phase,
            "download landed" if result.get("ok") else "download failed",
            data=result,
            artifacts=[{"path": result.get("path"), "sha256": result.get("sha256"), "size": result.get("size")}]
            if result.get("ok")
            else [],
            failure=None
            if result.get("ok")
            else {
                "error_class": result.get("error") or "download_not_landed",
                "symptoms": [result.get("error", "")],
                "recovery": {"command": result.get("recovery")} if result.get("recovery") else None,
            },
        ),
        compact=args.compact,
    )


def cmd_task(args: argparse.Namespace) -> int:
    if args.task_command == "download":
        args.output = (
            str(Path(args.out_dir).expanduser() / args.filename) if args.out_dir and args.filename else args.output
        )
        args.phase = "task.download"
        return cmd_download(args)
    raise RuntimeError(args.task_command)


