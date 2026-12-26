from __future__ import annotations

import sys

from .config import TOOL_NAME
from .envelope import fail
from .parser import REMOVED_COMMANDS, _retired_command, build_parser, subcommands
from .retired import RETIRED_COMMANDS


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cleaned = argv

    # Find command: skip flag values (args following --jq, --max-output, --allow-domains)
    flags_with_values = {"--jq", "--max-output", "--allow-domains", "--session-id"}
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
            recovery=f"{TOOL_NAME} schema",
            exit_code=2,
        )
    parser = build_parser()
    if command in subcommands(parser):
        pass # proceed to parser
    elif command in REMOVED_COMMANDS:
        from .parser import _removed_command

        return _removed_command(cleaned)
    elif command in RETIRED_COMMANDS:
        return _retired_command(cleaned)
    else:
        return fail(
            "args",
            f"unknown command: {command}",
            error_class="unknown_command",
            recovery=f"{TOOL_NAME} schema",
            exit_code=2,
        )
    args = parser.parse_args(cleaned)
    if command == "session" and args.session_command == "destroy":
        args.scoped_destroy = bool(args.label or args.port is not None)
    if command in {"go", "look"} and args.limit < 1:
        return fail("args", "--limit must be positive", error_class="invalid_args", exit_code=2)
    context = getattr(args, "context", None)
    ttl = getattr(args, "context_ttl", None)
    if (context is not None and (args.tab or args.active or args.reuse or (context == "new" and args.new_tab))
            or ttl is not None and (context != "new" or not 1 <= ttl <= 86400)):
        return fail("args", "conflicting --context selector or invalid idle seconds (1-86400 with new)",
                    error_class="invalid_args", exit_code=2)
    for selector in ("tab", "label", "target_id", "context", "context_id"):
        value = getattr(args, selector, None)
        if value is not None and not str(value).strip():
            return fail("args", "empty target selector", error_class="invalid_args", exit_code=2)
    if getattr(args, "active", False):
        from agent_browser.facade_common import LIVE_LABELS

        if command not in {"go", "do", "look", "eval", "fetch"} or getattr(args, "label", None) not in LIVE_LABELS:
            return fail("args", "--active requires a supported live page command", error_class="invalid_args", exit_code=2)
    if getattr(args, "tab", None) and (
        command not in {"go", "do", "look", "eval", "fetch", "wait", "screenshot", "browser-cdp-command", "task"}
        or getattr(args, "new_tab", False) or getattr(args, "active", False)
        or getattr(args, "target_id", None) not in (None, args.tab)
    ):
        return fail("args", "conflicting or unsupported --tab selector", error_class="invalid_args", exit_code=2)
    if getattr(args, "label", None) and command in {"open-new-tab", "new-tab", "close-tab", "target", "task", "session"}:
        from agent_browser.facade_common import emit_route_failure, reject_live_label, resolve_command_port

        route = resolve_command_port(args)
        if not route["ok"]:
            return emit_route_failure(command, route, args)
        if route.get("live_label"):
            return reject_live_label(command, args)
        args.port = route["port"]
        args.resolved_route = route
    elif getattr(args, "label", None) and command not in {
        "go", "do", "look", "eval", "fetch", "wait", "tabs", "list-tabs", "screenshot",
        "browser-cdp-command", "chrome-show", "chrome-hide",
    }:
        return fail("args", "unsupported --label for command", error_class="invalid_args", exit_code=2)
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
                exit_code=1,
            )

    try:
        if command not in {"schema", "help", "version"}:
            from agent_browser.state import migrate_legacy_state

            migrate_legacy_state()
            from agent_browser.context_route import dispatch
            from agent_browser.transport import close_pages

            try:
                return dispatch(args)
            finally:
                close_pages()
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        return fail(getattr(args, "command", "unknown"), str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
