from __future__ import annotations

from typing import Any


def diagnose_network(result: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    ctx_diag = (context or {}).get("diagnostics") if isinstance((context or {}).get("diagnostics"), dict) else {}
    blockers = list(ctx_diag.get("blockers") or [])
    next_action = str(ctx_diag.get("next_action") or "")
    if not result.get("ok"):
        blockers.insert(0, str(result.get("error") or "network_command_failed"))
        next_action = "agent-browser-cli bridge-up --compact"
    elif not next_action:
        next_action = "agent-browser-cli network list --compact"
    return {
        "next_action": next_action,
        "blockers": blockers,
        "phase": ctx_diag.get("phase") or "captured",
        "signals": ctx_diag.get("signals") or {},
    }


def diagnose_correlation(context: dict[str, Any]) -> dict[str, Any]:
    diag = context.get("diagnostics") if isinstance(context.get("diagnostics"), dict) else {}
    return {
        "next_action": diag.get("next_action") or "jsh cdp replay build <capture-dir> --compact",
        "blockers": list(diag.get("blockers") or []),
        "phase": diag.get("phase") or context.get("phase") or "hooked",
        "signals": diag.get("signals") or {},
    }
