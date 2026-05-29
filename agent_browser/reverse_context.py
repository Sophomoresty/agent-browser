from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

from .config import REVERSE_CONTEXT_DIR

SIGN_PARAM_NAMES = {
    "sign",
    "signature",
    "sig",
    "token",
    "w_rid",
    "wts",
    "nonce",
    "timestamp",
    "ts",
    "auth",
    "authorization",
    "access_key",
}


def now_ts() -> float:
    return time.time()


def infer_domain(value: str | None = None, *, fallback: str = "unknown") -> str:
    text = str(value or "").strip()
    if not text:
        return fallback
    try:
        parsed = urlparse(text)
        if parsed.hostname:
            return parsed.hostname.lower()
    except Exception:
        pass
    cleaned = text.split("/")[0].split(":")[0].strip().lower()
    return cleaned or fallback


def context_path(domain: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in (domain or "unknown")).strip("._") or "unknown"
    return REVERSE_CONTEXT_DIR / safe / "state.json"


def context_lock_path(domain: str) -> Path:
    return context_path(domain).with_suffix(".lock")


def empty_context(domain: str) -> dict[str, Any]:
    return {
        "schema": "reverse-context.v1",
        "domain": domain,
        "phase": "discovered",
        "updated_at": now_ts(),
        "browser": {"cdp_session": {"ok": False}},
        "network": {
            "monitoring": False,
            "captured_count": 0,
            "signed_count": 0,
            "signed_requests": [],
            "last_target_id": "",
        },
        "hooks": {"active": False, "event_count": 0, "events": [], "last_target_id": "", "session_id": ""},
        "correlations": {"verified": [], "uncorrelated_signed": []},
        "replay": {"attempts": 0, "verified": False, "last_attempt": None},
        "diagnostics": {
            "next_action": "agent-browser-cli network start --compact",
            "blockers": ["network_not_started"],
        },
    }


def load_context(domain: str) -> dict[str, Any]:
    path = context_path(domain)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else empty_context(domain)
    except Exception:
        return empty_context(domain)


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        with contextlib_suppress():
            Path(tmp).unlink()


class contextlib_suppress:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> bool:
        return True


def classify_signed(url: str, headers: dict[str, Any] | None = None) -> dict[str, Any]:
    parsed = urlparse(str(url or ""))
    params = {k: v for k, v in parse_qsl(parsed.query, keep_blank_values=True)}
    header_keys = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    matched_params = sorted(k for k in params if k.lower() in SIGN_PARAM_NAMES)
    matched_headers = sorted(k for k in header_keys if k.lower() in SIGN_PARAM_NAMES or k.lower() == "authorization")
    return {"signed": bool(matched_params or matched_headers), "params": matched_params, "headers": matched_headers}


def summarize_request(item: dict[str, Any]) -> dict[str, Any]:
    url = str(item.get("url") or "")
    signed = classify_signed(url, item.get("headers") if isinstance(item.get("headers"), dict) else {})
    return {
        "id": item.get("id") or item.get("requestId") or item.get("seq"),
        "requestId": item.get("requestId"),
        "url": url,
        "method": item.get("method") or "GET",
        "targetId": item.get("targetId") or "",
        "signed": signed["signed"],
        "sign_params": signed["params"],
        "sign_headers": signed["headers"],
    }


def compute_phase(ctx: dict[str, Any]) -> str:
    if (ctx.get("replay") or {}).get("verified"):
        return "replayed"
    verified = (ctx.get("correlations") or {}).get("verified") or []
    if verified:
        return "verified"
    hooks = ctx.get("hooks") if isinstance(ctx.get("hooks"), dict) else {}
    if hooks.get("active") and int(hooks.get("event_count") or 0) > 0:
        return "hooked"
    network = ctx.get("network") if isinstance(ctx.get("network"), dict) else {}
    if int(network.get("signed_count") or 0) > 0:
        return "signature_identified"
    if int(network.get("captured_count") or 0) > 0:
        return "captured"
    return "discovered"


def diagnostics_for(ctx: dict[str, Any]) -> dict[str, Any]:
    network = ctx.get("network") if isinstance(ctx.get("network"), dict) else {}
    hooks = ctx.get("hooks") if isinstance(ctx.get("hooks"), dict) else {}
    correlations = ctx.get("correlations") if isinstance(ctx.get("correlations"), dict) else {}
    blockers: list[str] = []
    next_action = "agent-browser-cli network start --compact"
    if not network.get("monitoring") and int(network.get("captured_count") or 0) == 0:
        blockers.append("network_not_started")
    elif int(network.get("signed_count") or 0) == 0:
        blockers.append("signed_request_not_identified")
        next_action = "agent-browser-cli network list --signed-only --compact"
    elif not hooks.get("active") or int(hooks.get("event_count") or 0) == 0:
        blockers.append("runtime_hook_missing")
        next_action = "jsh crypto-hook inject <url-or-current> --compact"
    elif not (correlations.get("verified") or []):
        blockers.append("signature_runtime_correlation_missing")
        next_action = "agent-browser-cli correlate --compact"
    else:
        next_action = "jsh cdp replay build <capture-dir> --compact"
    return {
        "phase": compute_phase(ctx),
        "next_action": next_action,
        "blockers": blockers,
        "signals": {
            "signed_count": int(network.get("signed_count") or 0),
            "hook_event_count": int(hooks.get("event_count") or 0),
            "correlation_count": len(correlations.get("verified") or []),
        },
    }


def save_context(ctx: dict[str, Any]) -> dict[str, Any]:
    domain = str(ctx.get("domain") or "unknown")
    ctx["updated_at"] = now_ts()
    ctx["phase"] = compute_phase(ctx)
    ctx["diagnostics"] = diagnostics_for(ctx)
    path = context_path(domain)
    _atomic_write(path, ctx)
    ctx["path"] = str(path)
    return ctx


def locked_update(domain: str, mutator: Any) -> dict[str, Any]:
    lock_path = context_lock_path(domain)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        ctx = load_context(domain)
        result = mutator(ctx)
        if isinstance(result, dict):
            ctx = result
        saved = save_context(ctx)
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        return saved


def update_browser_session(*, ok: bool, session_port: int, target_port: int, pid: int | None = None) -> dict[str, Any]:
    def mutate(ctx: dict[str, Any]) -> dict[str, Any]:
        ctx.setdefault("browser", {})["cdp_session"] = {
            "ok": bool(ok),
            "session_port": session_port,
            "target_port": target_port,
            "pid": pid,
        }
        return ctx

    return locked_update("global", mutate)


def update_network(
    domain: str,
    requests: list[dict[str, Any]],
    *,
    monitoring: bool = True,
    target_id: str = "",
    attached: bool = False,
    no_delta_reason: str = "",
) -> dict[str, Any]:
    def mutate(ctx: dict[str, Any]) -> dict[str, Any]:
        network = ctx.setdefault("network", {})
        summarized = [summarize_request(item) for item in requests if isinstance(item, dict)]
        signed = [item for item in summarized if item.get("signed")]
        can_count = bool(summarized and attached)
        network.update(
            {
                "monitoring": bool(monitoring and attached),
                "attached": bool(attached),
                "captured_count": max(int(network.get("captured_count") or 0), len(summarized) if can_count else 0),
                "signed_count": max(int(network.get("signed_count") or 0), len(signed) if can_count else 0),
                "last_target_id": target_id or network.get("last_target_id") or "",
                "last_no_delta_reason": no_delta_reason
                or ("" if summarized else network.get("last_no_delta_reason", "")),
            }
        )
        existing = network.get("signed_requests") if isinstance(network.get("signed_requests"), list) else []
        by_key = {str(item.get("id") or item.get("url")): item for item in existing if isinstance(item, dict)}
        if can_count:
            for item in signed:
                by_key[str(item.get("id") or item.get("url"))] = item
        network["signed_requests"] = list(by_key.values())[-80:]
        return ctx

    return locked_update(domain, mutate)


def update_hooks(
    domain: str,
    *,
    target_id: str = "",
    session_id: str = "",
    events: list[dict[str, Any]] | None = None,
    active: bool = True,
) -> dict[str, Any]:
    def mutate(ctx: dict[str, Any]) -> dict[str, Any]:
        hooks = ctx.setdefault("hooks", {})
        existing = hooks.get("events") if isinstance(hooks.get("events"), list) else []
        merged = [*existing, *(events or [])][-200:]
        hooks.update(
            {
                "active": bool(active),
                "event_count": max(int(hooks.get("event_count") or 0), len(merged)),
                "events": merged,
                "last_target_id": target_id or hooks.get("last_target_id") or "",
                "session_id": session_id or hooks.get("session_id") or "",
            }
        )
        return ctx

    return locked_update(domain, mutate)


def update_correlations(
    domain: str, verified: list[dict[str, Any]], uncorrelated: list[dict[str, Any]]
) -> dict[str, Any]:
    def mutate(ctx: dict[str, Any]) -> dict[str, Any]:
        ctx["correlations"] = {"verified": verified, "uncorrelated_signed": uncorrelated}
        return ctx

    return locked_update(domain, mutate)


def update_replay(domain: str, *, verified: bool, attempt: dict[str, Any]) -> dict[str, Any]:
    def mutate(ctx: dict[str, Any]) -> dict[str, Any]:
        replay = ctx.setdefault("replay", {})
        replay["attempts"] = int(replay.get("attempts") or 0) + 1
        replay["verified"] = bool(replay.get("verified") or verified)
        replay["last_attempt"] = attempt
        return ctx

    return locked_update(domain, mutate)
