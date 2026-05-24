from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any


def make(ok: bool, phase: str, summary: str, *, data: dict[str, Any] | None = None, next_command: str | None = None, failure: dict[str, Any] | None = None, artifacts: list[Any] | None = None, decision: str | None = None, confidence: float = 1.0, diagnostics: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": bool(ok),
        "schema": "ab.envelope.v1",
        "phase": phase,
        "summary": summary[:220],
        "decision": decision or ("continue" if ok else "recover"),
        "confidence": confidence,
        "data": data or {},
        "next": {"command": next_command, "reason": "next recommended action"} if next_command else None,
        "diagnostics": diagnostics,
        "artifacts": artifacts or [],
        "failure": failure,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def emit(payload: dict[str, Any], *, compact: bool = False, exit_code: int | None = None) -> int:
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2))
    if exit_code is not None:
        return exit_code
    return 0 if payload.get("ok") else 1


def fail(phase: str, summary: str, *, error_class: str = "command_failed", recovery: str | None = None, data: dict[str, Any] | None = None, compact: bool = False, exit_code: int = 1) -> int:
    failure = {"error_class": error_class, "symptoms": [summary], "recovery": {"command": recovery} if recovery else None}
    return emit(make(False, phase, summary, data=data, failure=failure), compact=compact, exit_code=exit_code)
