from __future__ import annotations

import os
import sys

from .config import TOOL_NAME
from .envelope import fail
from .parser import ACTIVE_COMMANDS, LABEL_COMMANDS, MANAGED_COMMANDS, TAB_COMMANDS, build_parser, subcommands
from .retired import retired_command


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # Find command: skip flag values (args following --jq, --max-output, --allow-domains)
    flags_with_values = {"--jq", "--max-output", "--allow-domains", "--session-id", "--profile"}
    command = None
    skip_next = False
    for a in argv:
        if skip_next:
            skip_next = False
            continue
        if a in flags_with_values:
            skip_next = True
            continue
        if not a.startswith("-"):
            command = a
            break
    if command is None and any(a in {"-h", "--help"} for a in argv):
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
    if command not in subcommands(parser):
        retired = retired_command(command)
        if retired is not None:
            return retired
        return fail(
            "args",
            f"unknown command: {command}",
            error_class="unknown_command",
            recovery=f"{TOOL_NAME} schema",
            exit_code=2,
        )
    args = parser.parse_args(argv)
    for key in ("label", "tab", "profile"):
        inner = vars(args).pop("inner_" + key, None)
        if inner is not None:
            if getattr(args, key, None) not in (None, inner):
                return fail("args", f"conflicting --{key} selectors", error_class="invalid_args", exit_code=2)
            setattr(args, key, inner)
    web_profile = getattr(args, "web_profile", None)
    if web_profile is not None:
        if args.profile is not None and args.profile != web_profile:
            return fail("args", "conflicting --profile selectors", error_class="invalid_args", exit_code=2)
        args.profile = web_profile
    if args.label in {"son", "union"} and command in ACTIVE_COMMANDS | {"tabs", "list-tabs"}:
        if args.user or args.profile is not None:
            return fail("args", "conflicting Chrome routes", error_class="invalid_args", exit_code=2)
        args.user, args.profile, args.label = True, args.label, None
        args.legacy_user_label = True
    if command == "web":
        args.user = True
    if getattr(args, "windows", False) and (not args.user or args.profile is not None):
        return fail("args", "--windows requires --user and no --profile", error_class="invalid_args", exit_code=2)
    if getattr(args, "native", False) or getattr(args, "window", None) is not None:
        from agent_browser.native_chrome import validate_native

        invalid = validate_native(args, argv)
        if invalid:
            return fail("args", invalid, error_class="invalid_args", exit_code=2)
    elif args.user:
        from agent_browser.web_facade import validate_user_args

        invalid = validate_user_args(args, argv)
        if invalid:
            return fail("args", invalid, error_class="invalid_args", exit_code=2)
    elif (
        args.profile is not None
        or command == "release"
        or getattr(args, "allow_user_navigation", False)
        or getattr(args, "task_name", None) is not None
    ):
        return fail("args", "user profile operations require --user", error_class="invalid_args", exit_code=2)
    if command == "do" and args.frame and args.wait:
        return fail("args", "frame actions require a separate wait", error_class="invalid_args", exit_code=2)
    if (
        command == "do"
        and args.batch is not None
        and any(arg is not None for arg in (args.ref, args.positional_value, args.value, args.wait, args.frame))
    ):
        return fail(
            "args", "do --batch takes step arguments inside the JSON array", error_class="invalid_args", exit_code=2
        )
    if command == "session" and args.session_command == "destroy":
        args.scoped_destroy = bool(args.label or args.port is not None)
    if command == "look" and args.limit is None:
        args.limit = 4000 if args.text else 12000 if args.simplified else 80
    if command in {"go", "look"} and args.limit < 1:
        return fail("args", "--limit must be positive", error_class="invalid_args", exit_code=2)
    if command == "look":
        from agent_browser.facade_common import LIVE_LABELS

        scoped = args.selector is not None or args.diff
        if (
            args.selector is not None
            and not args.selector.strip()
            or scoped
            and args.a11y
            or args.diff
            and (args.text or args.simplified)
            or args.depth < 0
            or (args.depth or args.all)
            and not args.a11y
            or args.label in LIVE_LABELS
            and (scoped or args.a11y or args.simplified or args.text)
        ):
            return fail(
                "args",
                "incompatible look options",
                error_class="invalid_args",
                recovery=f"{TOOL_NAME} schema look",
                exit_code=2,
            )
    context = getattr(args, "context", None)
    ttl = getattr(args, "context_ttl", None)
    if (
        context is not None
        and (args.tab or args.active or (context == "new" and args.new_tab))
        or ttl is not None
        and (context != "new" or not 1 <= ttl <= 86400)
    ):
        return fail(
            "args",
            "conflicting --context selector or invalid idle seconds (1-86400 with new)",
            error_class="invalid_args",
            exit_code=2,
        )
    for selector in ("tab", "label", "target_id", "context", "context_id"):
        value = getattr(args, selector, None)
        if value is not None and not str(value).strip():
            return fail("args", "empty target selector", error_class="invalid_args", exit_code=2)
    if getattr(args, "active", False) and not args.user:
        from agent_browser.facade_common import LIVE_LABELS

        if command not in ACTIVE_COMMANDS or getattr(args, "label", None) not in LIVE_LABELS:
            return fail(
                "args", "--active requires a supported live page command", error_class="invalid_args", exit_code=2
            )
    if getattr(args, "tab", None) and (
        (command not in TAB_COMMANDS and command != "release")
        or getattr(args, "new_tab", False)
        or (getattr(args, "active", False) and not args.user)
        or getattr(args, "target_id", None) not in (None, args.tab)
    ):
        return fail("args", "conflicting or unsupported --tab selector", error_class="invalid_args", exit_code=2)
    if getattr(args, "label", None) and command in MANAGED_COMMANDS:
        from agent_browser.facade_common import emit_route_failure, reject_live_label, resolve_command_port

        route = resolve_command_port(args)
        if not route["ok"]:
            return emit_route_failure(command, route, args)
        if route.get("live_label"):
            return reject_live_label(command, args)
        args.port = route["port"]
        args.resolved_route = route
    elif getattr(args, "label", None) and command not in LABEL_COMMANDS:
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
        if getattr(args, "native", False):
            from agent_browser.native_chrome import cmd_native

            return cmd_native(args)
        if args.user:
            from agent_browser.web_facade import cmd_web

            return cmd_web(args)
        if command in {"doctor", "self-test", "bridge-health", "instance-list"} or (
            command == "proxy" and args.proxy_command == "get"
        ):
            return int(args.func(args) or 0)
        if command not in {"schema", "help", "version"}:
            from agent_browser.state import migrate_legacy_state

            migrate_legacy_state()
            from agent_browser.context_route import dispatch
            from agent_browser.transport import close_pages

            try:
                return dispatch(args)
            finally:
                if os.environ.get("AB_RUNTIME_DAEMON") != "1":
                    close_pages()
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        return fail(getattr(args, "command", "unknown"), str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
