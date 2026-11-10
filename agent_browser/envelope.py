from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
UTC = timezone.utc
from typing import Any

_emit_max_output: int = 0
_emit_content_boundaries: bool = False
_emit_jq_filter: str = ""


def set_emit_globals(*, max_output: int = 0, content_boundaries: bool = False, jq_filter: str = "") -> None:
    global _emit_max_output, _emit_content_boundaries, _emit_jq_filter
    _emit_max_output = max_output
    _emit_content_boundaries = content_boundaries
    _emit_jq_filter = jq_filter


def make(
    ok: bool,
    phase: str,
    summary: str,
    *,
    data: dict[str, Any] | None = None,
    next_command: str | None = None,
    failure: dict[str, Any] | None = None,
    artifacts: list[Any] | None = None,
    decision: str | None = None,
    confidence: float = 1.0,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Lean envelope: ok/phase/summary/data always; failure and artifacts only
    # when they carry content. decision/confidence/next/diagnostics are
    # dropped from output (kept as accepted kwargs so callers do not break).
    payload: dict[str, Any] = {
        "ok": bool(ok),
        "schema": "ab.envelope.v1",
        "phase": phase,
        "summary": summary[:220],
        "data": data or {},
    }
    if failure:
        payload["failure"] = failure
    if artifacts:
        payload["artifacts"] = artifacts
    payload["generated_at"] = datetime.now(UTC).isoformat()
    return payload


def emit(
    payload: dict[str, Any],
    *,
    compact: bool = False,
    exit_code: int | None = None,
    max_output: int = 0,
    content_boundaries: bool = False,
) -> int:
    effective_max = max_output or _emit_max_output
    effective_boundaries = content_boundaries or _emit_content_boundaries

    output_data = payload
    if _emit_jq_filter:
        try:
            from agent_browser.jq_filter import apply_filter, format_output

            output_data = apply_filter(payload, _emit_jq_filter)
            raw = format_output(output_data)
            if effective_max > 0 and len(raw) > effective_max:
                raw = json.dumps({"truncated": True}, separators=(",", ":"))
                if len(raw) > effective_max:
                    raw = "null" if effective_max >= 4 else "0"
            if effective_boundaries:
                from agent_browser.security import wrap_content_boundaries

                raw = wrap_content_boundaries(raw)
            print(raw)
            if exit_code is not None:
                return exit_code
            return 0 if payload.get("ok") else 1
        except Exception:
            pass

    output_payload = deepcopy(payload)
    raw = json.dumps(
        output_payload, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2
    )
    if effective_max > 0 and len(raw) > effective_max:
        output_payload = _bounded_payload(output_payload, effective_max)
        raw = json.dumps(
            output_payload, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2
        )
        if len(raw) > effective_max:
            minimal = json.dumps(
                {"ok": bool(payload.get("ok")), "truncated": True}, separators=(",", ":")
            )
            raw = minimal if len(minimal) <= effective_max else ("null" if effective_max >= 4 else "0")
    if effective_boundaries:
        from agent_browser.security import wrap_content_boundaries

        raw = wrap_content_boundaries(raw)
    print(raw)
    if exit_code is not None:
        return exit_code
    return 0 if payload.get("ok") else 1


def _bounded_payload(payload: dict[str, Any], budget: int) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    retained = {
        key: value
        for key, value in data.items()
        if key in {"sessionId", "targetId", "leaseId", "counts", "artifact", "artifacts", "error"}
    }
    truncated = _truncate_data(retained or data, max(budget - 300, 50))
    return {
        **payload,
        "data": truncated,
        "truncated_output": True,
        "truncation": {"mode": "structural", "budget": budget},
    }


def _truncate_data(data: dict[str, Any], budget: int) -> dict[str, Any]:
    serialized = json.dumps(data, ensure_ascii=False)
    if len(serialized) <= budget:
        return data
    if isinstance(data.get("text"), str) and len(data["text"]) > 500:
        data["text"] = data["text"][: budget // 2] + "...[truncated]"
        data["truncated"] = True
    if isinstance(data.get("snapshot"), dict):
        snap = data["snapshot"]
        if isinstance(snap.get("text"), str) and len(snap["text"]) > 500:
            snap["text"] = snap["text"][: budget // 3] + "...[truncated]"
            snap["truncated"] = True
        if isinstance(snap.get("refs"), list) and len(snap["refs"]) > 20:
            snap["refs"] = snap["refs"][:20]
            snap["refs_truncated"] = True
    return data


def fail(
    phase: str,
    summary: str,
    *,
    error_class: str = "command_failed",
    recovery: str | None = None,
    data: dict[str, Any] | None = None,
    compact: bool = False,
    exit_code: int = 1,
) -> int:
    failure = {
        "error_class": error_class,
        "symptoms": [summary],
        "recovery": {"command": recovery} if recovery else None,
    }
    return emit(make(False, phase, summary, data=data, failure=failure), compact=compact, exit_code=exit_code)
