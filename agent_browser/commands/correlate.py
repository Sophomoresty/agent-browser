from __future__ import annotations

import argparse
import json
from typing import Any
from urllib.parse import parse_qsl, urlparse

from agent_browser.diagnostics import diagnose_correlation
from agent_browser.envelope import emit, make
from agent_browser.reverse_context import SIGN_PARAM_NAMES, infer_domain, load_context, update_correlations


def _event_text(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False, sort_keys=True, default=str)


def _token_values(url: str) -> list[str]:
    params = [(str(k), str(v)) for k, v in parse_qsl(urlparse(str(url or "")).query, keep_blank_values=True)]
    return [v for k, v in params if k.lower() in SIGN_PARAM_NAMES and len(v) >= 6]


def _match_signed(signed: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    url = str(signed.get("url") or "")
    values = _token_values(url)
    matches: list[dict[str, Any]] = []
    for event in events:
        text = _event_text(event)
        hit_values = [v for v in values if v and v in text]
        if hit_values:
            matches.append(
                {
                    "eventSeq": event.get("seq"),
                    "library": event.get("library"),
                    "method": event.get("method"),
                    "hitValues": hit_values[:5],
                    "hitParams": [],
                }
            )
    return matches


def cmd_correlate(args: argparse.Namespace) -> int:
    domain = getattr(args, "domain", "") or infer_domain(getattr(args, "url", "") or "global")
    ctx = load_context(domain)
    network = ctx.get("network") if isinstance(ctx.get("network"), dict) else {}
    hooks = ctx.get("hooks") if isinstance(ctx.get("hooks"), dict) else {}
    signed = [item for item in (network.get("signed_requests") or []) if isinstance(item, dict)]
    events = [item for item in (hooks.get("events") or []) if isinstance(item, dict)]
    verified: list[dict[str, Any]] = []
    uncorrelated: list[dict[str, Any]] = []
    for item in signed:
        matches = _match_signed(item, events)
        row = {"request": item, "matches": matches}
        if matches:
            verified.append(row)
        else:
            uncorrelated.append(item)
    ctx = update_correlations(domain, verified, uncorrelated)
    diag = diagnose_correlation(ctx)
    ok = bool(verified) or (not signed and not events)
    data = {
        "domain": domain,
        "context": {"path": ctx.get("path"), "phase": ctx.get("phase")},
        "signedCount": len(signed),
        "hookEventCount": len(events),
        "verified": verified[:50],
        "uncorrelatedSigned": uncorrelated[:50],
    }
    summary = f"{len(verified)} correlations" if verified else "no signature/runtime correlation yet"
    return emit(
        make(
            ok,
            "correlate",
            summary,
            data=data,
            next_command=diag["next_action"],
            diagnostics=diag,
            confidence=1.0 if verified else 0.45,
        ),
        compact=args.compact,
        exit_code=0,
    )
