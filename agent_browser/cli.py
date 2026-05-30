from __future__ import annotations

import os
import sys

from .config import TOOL_NAME
from .envelope import fail
from .retired import RETIRED_COMMANDS

NEW_COMMANDS = {
    "doctor",
    "schema",
    "self-test",
    "audit",
    "bridge-up",
    "bridge-health",
    "cookie-sync",
    "help",
    "browser-cdp-command",
    "tabs-cleanup",
    "browser-hygiene",
    "download",
    "upload",
    "task",
    "observe",
    "act",
    "open-and-scan",
    "page-fetch",
    "wait-page",
    "sync-user-session",
    "live",
    "chrome-show",
    "chrome-hide",
    "site",
    "bridge-state",
    "chrome-state",
    "extension-path",
    "ext-path",
    "engine",
    "usage-audit",
    "storage-find",
    "list-tabs",
    "tabs",
    "open-new-tab",
    "new-tab",
    "scan-page",
    "scan",
    "close-tab",
    "target",
    "network",
    "correlate",
    "batch",
    "screenshot",
    "diff",
    "vault",
    "daemon",
    "react",
    "perf",
    "go",
    "look",
    "do",
    "fetch",
    "eval",
    "wait",
    "hook",
    "capture",
    "adapter",
    "session",
    "proxy",
    "inspect",
    "vitals",
    "site-knowledge",
}


from .parser import _retired_command, build_parser  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    compact = "--compact" in argv or bool(os.environ.get("AGENT_BROWSER_COMPACT"))
    cleaned = [a for a in argv if a != "--compact"]

    # Find command: skip flag values (args following --jq, --max-output, --allow-domains)
    flags_with_values = {"--jq", "--max-output", "--allow-domains"}
    command = None
    skip_next = False
    for a in cleaned:
        if skip_next:
            skip_next = False
            continue
        if a in flags_with_values:
            skip_next = True
            continue
        if not a.startswith("-"):
            command = a
            break
    if command is None and any(a in {"-h", "--help"} for a in cleaned):
        parser = build_parser()
        parser.print_help()
        return 0
    if command is None:
        return fail(
            "args",
            "missing command",
            error_class="missing_command",
            recovery=f"{TOOL_NAME} schema --compact",
            compact=compact,
            exit_code=2,
        )
    if command in NEW_COMMANDS:
        pass  # proceed to parser
    elif command in RETIRED_COMMANDS:
        return _retired_command(cleaned, compact=compact)
    else:
        return fail(
            "args",
            f"unknown command: {command}",
            error_class="unknown_command",
            recovery=f"{TOOL_NAME} schema --compact",
            compact=compact,
            exit_code=2,
        )
    parser = build_parser()
    args = parser.parse_args(cleaned)
    args.compact = compact or bool(getattr(args, "compact", False))
    args.max_output = int(getattr(args, "max_output", 0) or 0)
    args.content_boundaries = bool(getattr(args, "content_boundaries", False))
    args.allow_domains = str(getattr(args, "allow_domains", "") or "")
    jq_filter = str(getattr(args, "jq", "") or "")

    from agent_browser.envelope import set_emit_globals

    set_emit_globals(max_output=args.max_output, content_boundaries=args.content_boundaries, jq_filter=jq_filter)

    if args.allow_domains and hasattr(args, "url") and getattr(args, "url", None):
        from agent_browser.security import check_domain

        domains = [d.strip() for d in args.allow_domains.split(",") if d.strip()]
        check = check_domain(args.url, domains)
        if not check["allowed"]:
            return fail(
                "security",
                f"domain not allowed: {check.get('host', '')}",
                error_class="policy_violation",
                recovery=f"allowed domains: {','.join(domains)}",
                data=check,
                compact=args.compact,
                exit_code=1,
            )

    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        return fail(getattr(args, "command", "unknown"), str(exc), compact=args.compact)


if __name__ == "__main__":
    raise SystemExit(main())
