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

# Reuse config's regex so validation here can never drift from the charset that
# config uses to construct the path.
from agent_browser.config import SESSION_ID_RE


def _assert_session_id_valid() -> None:
    """Hard-fail (exit 2) if AB_SESSION_ID is set but malformed. An unset/empty
    value is fine — config falls back to the ``default`` session."""
    raw = os.environ.get("AB_SESSION_ID", "").strip()
    if raw and not SESSION_ID_RE.match(raw):
        sys.stderr.write(
            f"agent-browser-cli: invalid AB_SESSION_ID {raw!r}; "
            "allowed chars [A-Za-z0-9_-], length 1-64\n"
        )
        raise SystemExit(2)


def main(argv: list[str] | None = None) -> int:
    _assert_session_id_valid()
    from agent_browser.state import migrate_legacy_state

    migrate_legacy_state()
    from agent_browser.cli import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
