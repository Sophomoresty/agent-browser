from __future__ import annotations

import argparse
from pathlib import Path

from agent_browser.downloads import browser_download
from agent_browser.envelope import emit, fail, make


def cmd_download(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser()
    result = browser_download(
        args.url,
        output,
        port=args.port,
        timeout=args.timeout,
        target_id=getattr(args, "tab", "") or "",
    )
    if getattr(args, "context_lease", None) is not None:
        result["contextId"] = args.context_lease["context_id"]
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
                "stage": "download",
                "recovery": {"command": f"br tabs --port {args.port}"},
            },
        ),
    )


def cmd_task(args: argparse.Namespace) -> int:
    if args.task_command == "download":
        if args.output and args.filename is not None:
            return fail("task.download", "--filename requires --out-dir", error_class="invalid_args", exit_code=2)
        if not args.output:
            args.filename = "download.bin" if args.filename is None else args.filename
            if not args.filename or Path(args.filename).name != args.filename or args.filename in {".", ".."}:
                return fail(
                    "task.download", "filename must be a single file name", error_class="invalid_args", exit_code=2
                )
            args.output = str(Path(args.out_dir).expanduser() / args.filename)
        args.phase = "task.download"
        return cmd_download(args)
    raise RuntimeError(args.task_command)
