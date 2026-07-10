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
        sys.stderr.write(f"agent-browser-cli: {exc}\n")
        raise SystemExit(2) from exc


def main(argv: list[str] | None = None) -> int:
    actual_argv = list(sys.argv[1:] if argv is None else argv)
    _resolve_cli_session(actual_argv)
    from agent_browser.state import migrate_legacy_state

    migrate_legacy_state()
    from agent_browser.cli import main as cli_main

    return cli_main(actual_argv)


if __name__ == "__main__":
    raise SystemExit(main())
