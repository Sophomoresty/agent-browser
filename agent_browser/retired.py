"""Point old clients at real, non-mutating discovery commands."""

from __future__ import annotations

from .config import TOOL_NAME
from .envelope import fail

# Preserve the two historical error classes. Never suggest an action on a guessed ref.
_LEGACY = {
    "schema bridge-up": "start restart _serve",
    "bridge-health": "status wait-tabs list-extensions",
    "doctor": "logs",
    "tabs": "switch-tab bindings",
    "schema go": "open-url open bind discourse-extract",
    "schema close-tab": "stop unbind",
    "schema look": "observe trace snapshot",
    "schema do": "act click hover check uncheck fill type select get press scroll",
    "schema fetch": "page-fetch",
    "schema wait": "wait-page wait-old",
    "schema eval": "execute-js js console errors back forward refresh",
    "schema browser-cdp-command": "cdp-command cdp-batch",
    "schema screenshot": "capture-page-screenshot screenshot-old",
    "schema": "guide print-to-pdf adapter site-knowledge cookies get-cookies",
}
_REMOVED = {
    "doctor": "audit usage-audit extension-path ext-path engine",
    "bridge-health": "bridge-state chrome-state",
    "schema go": "open-and-scan",
    "schema look": "scan-page scan inspect react diff",
    "tabs": "tabs-cleanup browser-hygiene",
    "schema task download": "download",
    "schema do": "upload batch",
    "schema": "network correlate storage-find cookie-sync sync-user-session cookie-setup vault daemon perf vitals hook capture",
}


def retired_command(command: str) -> int | None:
    for routes, error in ((_LEGACY, "legacy_command_removed"), (_REMOVED, "command_removed")):
        for destination, names in routes.items():
            if command in names.split():
                recovery = f"{TOOL_NAME} {destination}"
                return fail(
                    "args",
                    f"command removed: {command}",
                    error_class=error,
                    recovery=recovery,
                    data={"command": command, "replacement": recovery},
                    exit_code=2,
                )
    return None
