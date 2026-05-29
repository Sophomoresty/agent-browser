from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
from typing import Any

from agent_browser import cdp
from agent_browser.commands.page import select_tab, wait_ready
from agent_browser.envelope import emit, make

REDACTED_VALUE = "<redacted>"


def _redact_storage_result(result: dict[str, Any], *, include_sensitive: bool) -> dict[str, Any]:
    out = dict(result)
    if include_sensitive:
        return out
    if out.get("value") is not None:
        out["value"] = REDACTED_VALUE
    if isinstance(out.get("cookies"), list):
        out["cookies"] = [{k: v for k, v in c.items() if k != "value"} for c in out["cookies"] if isinstance(c, dict)]
    return out


def _jwt_payload(value: str) -> dict[str, Any]:
    parts = str(value or "").split(".")
    if len(parts) < 2:
        return {}
    try:
        raw = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(raw.encode()).decode("utf-8", "replace"))
    except Exception:
        return {}


def _storage_expr(storage_type: str, key: str) -> str:
    if storage_type == "localStorage":
        return f"(() => {{ const key={json.dumps(key)}; const v=localStorage.getItem(key); return {{type:'localStorage', key, found:v!==null, value:v}}; }})()"
    if storage_type == "sessionStorage":
        return f"(() => {{ const key={json.dumps(key)}; const v=sessionStorage.getItem(key); return {{type:'sessionStorage', key, found:v!==null, value:v}}; }})()"
    return "({found:false,type:'unsupported'})"


def _fixture_storage(args: argparse.Namespace) -> dict[str, Any] | None:
    fixture = getattr(args, "fixture_json", "") or ""
    if not fixture:
        return None
    data = json.loads(Path(fixture).expanduser().read_text(encoding="utf-8", errors="replace"))
    bucket = data.get(args.type, {}) if isinstance(data, dict) else {}
    if args.type == "cookies":
        cookies = bucket if isinstance(bucket, list) else data.get("cookies", []) if isinstance(data, dict) else []
        matches = [c for c in cookies if isinstance(c, dict) and c.get("name") == args.key]
        result = {
            "type": "cookies",
            "key": args.key,
            "found": bool(matches),
            "cookies": [{k: v for k, v in c.items() if k != "value"} for c in matches[:10]],
            "value": matches[0].get("value") if matches else None,
        }
    else:
        value = bucket.get(args.key) if isinstance(bucket, dict) else None
        result = {"type": args.type, "key": args.key, "found": value is not None, "value": value}
    return {"tab": {"id": "fixture", "url": args.origin}, "result": result}


def _live_storage(args: argparse.Namespace) -> tuple[dict[str, Any] | None, dict[str, Any] | None, int | None]:
    selected = select_tab(args.port, url=args.origin, target_id=getattr(args, "target_id", None), open_new=False)
    if not selected.get("ok"):
        code = emit(
            make(
                False,
                "storage-find",
                "tab not found",
                data=selected,
                failure={
                    "error_class": "tab_no_match",
                    "symptoms": [selected.get("error", "")],
                    "recovery": {"command": "agent-browser-cli open-and-scan <origin> --compact"},
                },
            ),
            compact=args.compact,
        )
        return None, None, code
    tab = selected["tab"]
    if args.origin:
        wait_ready(args.port, tab["id"], timeout=10.0, expected_url=args.origin)
    if args.type in {"localStorage", "sessionStorage"}:
        probe = cdp.eval_tab(args.port, tab["id"], _storage_expr(args.type, args.key), timeout=10)
        value = probe.get("response", {}).get("result", {}).get("result", {}).get("value") if probe.get("ok") else None
        result = (
            value
            if isinstance(value, dict)
            else {"type": args.type, "key": args.key, "found": False, "error": probe.get("error")}
        )
        return tab, result, None
    if args.type == "cookies":
        info = cdp.version(args.port)
        cookies = []
        if info and info.get("webSocketDebuggerUrl"):
            probe = cdp.node_cdp_call(info["webSocketDebuggerUrl"], "Storage.getCookies", {}, timeout=10)
            cookies = probe.get("response", {}).get("result", {}).get("cookies", []) if probe.get("ok") else []
        host = args.origin.split("//")[-1].split("/")[0]
        matches = [
            c for c in cookies if c.get("name") == args.key and (not args.origin or host in (c.get("domain") or ""))
        ]
        result = {
            "type": "cookies",
            "key": args.key,
            "found": bool(matches),
            "cookies": [{k: v for k, v in c.items() if k != "value"} for c in matches[:10]],
            "value": matches[0].get("value") if matches and args.include_sensitive else None,
        }
        return tab, result, None
    return tab, {"type": args.type, "key": args.key, "found": False, "unsupported": True}, None


def cmd_storage_find(args: argparse.Namespace) -> int:
    fixture_result = _fixture_storage(args)
    if fixture_result is not None:
        tab = fixture_result["tab"]
        result = fixture_result["result"]
    else:
        tab, result, early_code = _live_storage(args)
        if early_code is not None:
            return early_code
        assert tab is not None and result is not None
    raw_value = str(result.get("value") or "")
    decoded = _jwt_payload(raw_value) if args.decode_jwt and raw_value else {}
    safe_result = _redact_storage_result(result, include_sensitive=bool(args.include_sensitive))
    data = {
        "origin": args.origin,
        "profile": args.profile,
        "targetId": tab.get("id"),
        "pageUrl": tab.get("url"),
        "query": {"type": args.type, "key": args.key},
        "result": safe_result,
        "jwt_decoded": {k: decoded.get(k) for k in ("sub", "exp", "iat", "token_version") if k in decoded},
    }
    return emit(
        make(
            bool(result.get("found")),
            "storage-find",
            "storage key found" if result.get("found") else "storage key missing",
            data=data,
            failure=None
            if result.get("found")
            else {
                "error_class": "storage_key_missing",
                "symptoms": [args.key],
                "recovery": {"command": "agent-browser-cli observe --mode refs --compact"},
            },
        ),
        compact=args.compact,
    )
