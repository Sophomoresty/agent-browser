"""Console-script entry point.

This wrapper exists to give CLI users a hard failure on a malformed
``AB_SESSION_ID`` (exit code 2 with a clear message) instead of silently
falling back to the ``default`` session.

The actual trust boundary that keeps per-session paths inside STATE_DIR is
``config.sanitize_session_id``: ``config.SESSION_ID`` is resolved and validated
at import time, independently of this entry point, so every import path
(direct ``import agent_browser.config``, pytest, the daemon) is safe even if it
never runs through here. This wrapper only adds the user-facing strictness on
top of that defense-in-depth.
"""

from __future__ import annotations

import os
import sys

from agent_browser.identity import resolve_session_id, session_id_from_argv, session_source


def _resolve_cli_session(argv: list[str]) -> None:
    try:
        explicit = session_id_from_argv(argv)
        os.environ["AB_SESSION_SOURCE"] = session_source(explicit)
        if explicit is not None:
            os.environ["AB_SESSION_ID"] = explicit
        os.environ["AB_SESSION_ID"] = resolve_session_id()
    except ValueError as exc:
        from agent_browser.envelope import fail

        raise SystemExit(fail("args", str(exc), error_class="invalid_session", exit_code=2)) from exc


def main(argv: list[str] | None = None) -> int:
    actual_argv = list(sys.argv[1:] if argv is None else argv)
    _resolve_cli_session(actual_argv)
    if _use_runtime(actual_argv):
        from agent_browser.runtime_daemon import RuntimeCwdError, RuntimeLockError, dispatch

        try:
            response = dispatch(actual_argv)
        except RuntimeCwdError:
            from agent_browser.envelope import fail

            return fail(
                "runtime",
                "Working directory unavailable. Check the directory before running the command.",
                error_class="runtime_cwd_unavailable",
                recovery="pwd -P",
            )
        except RuntimeLockError:
            from agent_browser.envelope import fail

            return fail(
                "runtime",
                "Cannot lock this session. No command was sent. Check state directory permissions.",
                error_class="runtime_lock_unavailable",
                recovery="br self-test",
            )
        except (OSError, RuntimeError, ValueError):
            return _runtime_unconfirmed(actual_argv)
        sys.stdout.write(response["stdout"])
        if response["stderr"]:
            sys.stderr.write(response["stderr"])
        return response["code"]
    from agent_browser.cli import main as cli_main

    return cli_main(actual_argv)


def _runtime_unconfirmed(argv: list[str]) -> int:
    from agent_browser.envelope import emit, make

    session = os.environ["AB_SESSION_ID"]
    user = "--user" in argv or _command_name(argv) == "web"
    # Listing tabs without the original profile may select a different
    # browser after a disconnect. Recheck availability before reading a tab.
    check = "doctor --user" if user else "doctor"
    return emit(
        make(
            False,
            "runtime",
            "Command outcome unknown. Do not replay. Verify the target and effects with read-only checks.",
            data={"sessionId": session},
            failure={
                "error_class": "runtime_unconfirmed",
                "stage": "dispatch",
                "replay": False,
                "recovery": {"command": f"br --session-id={session} {check}"},
            },
        )
    )


def _command_name(argv: list[str]) -> str | None:
    flags_with_values = {"--jq", "--max-output", "--allow-domains", "--session-id", "--profile"}
    for index, item in enumerate(argv):
        if item in flags_with_values:
            continue
        if index and argv[index - 1] in flags_with_values:
            continue
        if not item.startswith("-"):
            return item
    return None


def _use_runtime(argv: list[str]) -> bool:
    if os.environ.get("AB_RUNTIME_DAEMON") == "1" or os.environ.get("AB_DISABLE_RUNTIME") == "1":
        return False
    command = _command_name(argv)
    options = argv[: argv.index("--")] if "--" in argv else argv
    if any(item in {"-h", "--help"} for item in argv) or (command == "go" and "--native" in options):
        return False
    return command not in {
        None,
        "schema",
        "help",
        "version",
        "setup",
        "mcp",
        "doctor",
        "self-test",
        "bridge-health",
        "instance-list",
        "proxy",
        "tabs",
        "list-tabs",
    }


if __name__ == "__main__":
    raise SystemExit(main())
