from __future__ import annotations

import argparse
import json
from typing import Any
from urllib.parse import parse_qsl, urlparse

from agent_browser import cdp, cdp_session
from agent_browser.config import CDP_SESSION_PORT
from agent_browser.diagnostics import diagnose_network
from agent_browser.envelope import emit, fail, make
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.reverse_context import classify_signed, infer_domain, update_network
from agent_browser.target_lifecycle import current_session_lease, target_ownership


def _resolve_target(port: int, target_id: str | None) -> dict[str, Any] | None:
    tabs = cdp.tabs(port)
    if target_id:
        if not target_ownership(target_id, session_owner_str(), port).get("ok"):
            return None
        return next((t for t in tabs if t.get("id") == target_id), None)
    page_tabs = [t for t in tabs if t.get("type") == "page" and not str(t.get("url") or "").startswith("devtools://")]
    # Prefer the sticky tab (last go/look/eval target) so network attaches to the
    # page the agent is working with, consistent with screenshot/look.
    try:
        from agent_browser.state import read_refs

        sticky_id = read_refs().get("targetId")
    except Exception:
        sticky_id = None
    if sticky_id:
        if not target_ownership(str(sticky_id), session_owner_str(), port).get("ok"):
            return None
        sticky = next((t for t in page_tabs if t.get("id") == sticky_id), None)
        if sticky:
            return sticky
    lease = current_session_lease(port)
    return next((tab for tab in page_tabs if tab.get("id") == (lease or {}).get("targetId")), None)


def _session_target_url(port: int, target_id: str = "") -> str:
    try:
        state = cdp_session.status(port=port)
    except Exception:
        return ""
    sessions = state.get("sessions") if isinstance(state.get("sessions"), list) else []
    for sess in sessions:
        if not isinstance(sess, dict):
            continue
        if target_id and str(sess.get("targetId") or "") != str(target_id):
            continue
        return str(sess.get("url") or "")
    return ""


def _event_requests(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        method = str(event.get("method") or "")
        params = event.get("params") if isinstance(event.get("params"), dict) else {}
        request_id = str(params.get("requestId") or event.get("seq") or "")
        if method == "Network.requestWillBeSent":
            req = params.get("request") if isinstance(params.get("request"), dict) else {}
            url = str(req.get("url") or "")
            row = rows.setdefault(request_id, {"requestId": request_id})
            signed = classify_signed(url, req.get("headers") if isinstance(req.get("headers"), dict) else {})
            row.update(
                {
                    "id": event.get("seq"),
                    "seq": event.get("seq"),
                    "targetId": event.get("targetId"),
                    "url": url,
                    "method": req.get("method") or "GET",
                    "headers": req.get("headers") or {},
                    "postData": req.get("postData"),
                    "signed": signed["signed"],
                    "sign_params": signed["params"],
                    "sign_headers": signed["headers"],
                }
            )
        elif method == "Network.responseReceived":
            resp = params.get("response") if isinstance(params.get("response"), dict) else {}
            row = rows.setdefault(request_id, {"requestId": request_id})
            row.update(
                {
                    "status": resp.get("status"),
                    "mimeType": resp.get("mimeType"),
                    "responseHeaders": resp.get("headers") or {},
                    "url": row.get("url") or resp.get("url") or "",
                }
            )
        elif method == "Network.loadingFailed":
            row = rows.setdefault(request_id, {"requestId": request_id})
            row["errorText"] = params.get("errorText")
    return sorted(rows.values(), key=lambda r: int(r.get("seq") or 0))


def _query_map(url: str) -> dict[str, str]:
    return {k: v for k, v in parse_qsl(urlparse(url).query, keep_blank_values=True)}


def _header_map(headers: dict[str, Any]) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in (headers or {}).items()}


def _diff_maps(a: dict[str, str], b: dict[str, str]) -> dict[str, Any]:
    keys = sorted(set(a) | set(b))
    same = [k for k in keys if a.get(k) == b.get(k)]
    changed = {k: {"left": a.get(k), "right": b.get(k)} for k in keys if k in a and k in b and a.get(k) != b.get(k)}
    added = {k: b[k] for k in keys if k not in a and k in b}
    removed = {k: a[k] for k in keys if k in a and k not in b}
    return {"same": same, "changed": changed, "added": added, "removed": removed}


def _load_requests(args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    session_port = int(getattr(args, "session_port", CDP_SESSION_PORT) or CDP_SESSION_PORT)
    if not cdp_session.status(port=session_port).get("ok"):
        cdp_session.ensure_session(port=session_port)
    raw = cdp_session.events(
        target_id=getattr(args, "target_id", "") or "",
        since=int(getattr(args, "since", 0) or 0),
        domain="Network",
        limit=int(getattr(args, "limit", 200) or 200),
        port=session_port,
    )
    requests = _event_requests(raw.get("events") if isinstance(raw.get("events"), list) else [])
    if getattr(args, "filter", None):
        requests = [r for r in requests if str(args.filter) in str(r.get("url") or "")]
    if getattr(args, "signed_only", False):
        requests = [r for r in requests if r.get("signed")]
    return requests, raw


def cmd_network(args: argparse.Namespace) -> int:
    action = args.network_command
    if action == "start":
        target = _resolve_target(args.port, getattr(args, "target_id", None))
        if not target:
            return fail(
                "network.start",
                "target_not_found",
                error_class="target_not_found",
                recovery="agent-browser-cli open-new-tab about:blank --compact",
                compact=args.compact,
            )
        sess = cdp_session.attach(
            str(target.get("id") or ""),
            domains=["Network"],
            filter_text=getattr(args, "filter", "") or "",
            port=args.session_port,
            target_port=args.port,
        )
        domain = infer_domain(target.get("url") or getattr(args, "filter", "") or "global")
        ctx = update_network(
            domain,
            [],
            monitoring=bool(sess.get("ok")),
            target_id=str(target.get("id") or ""),
            attached=bool(sess.get("ok")),
        )
        data = {
            "target": {k: target.get(k) for k in ("id", "type", "url", "title")},
            "session": sess,
            "context": {"domain": domain, "path": ctx.get("path"), "phase": ctx.get("phase")},
        }
        ok = bool(sess.get("ok"))
        diag = diagnose_network({"ok": ok}, ctx)
        return emit(
            make(
                ok,
                "network.start",
                "network capture attached" if ok else "network attach failed",
                data=data,
                next_command=diag["next_action"],
                diagnostics=diag,
                failure=None
                if ok
                else {
                    "error_class": str(sess.get("error") or "cdp_session_attach_failed"),
                    "symptoms": [str(sess.get("error") or "attach failed")],
                    "recovery": {"command": "agent-browser-cli bridge-up --compact"},
                },
            ),
            compact=args.compact,
        )
    if action == "stop":
        result = cdp_session.detach(getattr(args, "target_id", "") or "")
        return emit(
            make(bool(result.get("ok")), "network.stop", "network capture detached", data=result), compact=args.compact
        )
    if action == "list":
        requests, raw = _load_requests(args)
        session_url = _session_target_url(
            int(getattr(args, "session_port", CDP_SESSION_PORT) or CDP_SESSION_PORT),
            getattr(args, "target_id", "") or "",
        )
        domain_source = (
            session_url or (requests[0].get("url") if requests else "") or getattr(args, "filter", "") or "global"
        )
        domain = infer_domain(domain_source)
        event_count = int(raw.get("count") or len(requests) or 0)
        attached = bool(raw.get("ok") and event_count > 0 and requests)
        raw_ok = bool(raw.get("ok", False))
        ctx = update_network(
            domain,
            requests,
            monitoring=attached,
            target_id=getattr(args, "target_id", "") or "",
            attached=attached,
            no_delta_reason="no_network_delta" if not requests else "",
        )
        diag = diagnose_network({"ok": raw_ok, "error": raw.get("error")}, ctx)
        data = {
            "count": len(requests),
            "requests": requests[: int(getattr(args, "limit", 200) or 200)],
            "raw": {
                "lastSeq": raw.get("lastSeq"),
                "eventCount": raw.get("count"),
                "ok": raw.get("ok"),
                "error": raw.get("error"),
            },
            "context": {"domain": domain, "path": ctx.get("path"), "phase": ctx.get("phase")},
        }
        failure = (
            None
            if raw_ok
            else {
                "error_class": "network_command_failed",
                "symptoms": [str(raw.get("error") or "cdp_session_events_failed")],
                "recovery": {"command": "agent-browser-cli network start --compact"},
            }
        )
        return emit(
            make(
                raw_ok,
                "network.list",
                f"{len(requests)} requests" if raw_ok else "network list failed",
                data=data,
                next_command=diag["next_action"],
                diagnostics=diag,
                failure=failure,
            ),
            compact=args.compact,
        )
    if action == "inspect":
        requests, _raw = _load_requests(args)
        wanted = str(getattr(args, "request_id", "") or "")
        item = next((r for r in requests if str(r.get("id")) == wanted or str(r.get("requestId")) == wanted), None)
        if not item:
            return fail(
                "network.inspect",
                "request_not_found",
                error_class="request_not_found",
                recovery="agent-browser-cli network list --compact",
                compact=args.compact,
            )
        body = None
        if getattr(args, "include_body", False) and item.get("requestId"):
            target_for_body = getattr(args, "target_id", "") or str(item.get("targetId") or "")
            if not target_for_body:
                failure = {
                    "error_class": "target_id_required_for_body",
                    "symptoms": ["request has no targetId and --target-id was not provided"],
                    "recovery": {"command": "agent-browser-cli network list --compact"},
                }
                return emit(
                    make(
                        False,
                        "network.inspect",
                        "target id required for body",
                        data={"request": item, "body": None},
                        failure=failure,
                    ),
                    compact=args.compact,
                )
            body = cdp_session.command(
                target_for_body, "Network.getResponseBody", {"requestId": item.get("requestId")}, port=args.session_port
            )
        return emit(
            make(True, "network.inspect", "request inspected", data={"request": item, "body": body}),
            compact=args.compact,
        )
    if action == "diff":
        requests, _raw = _load_requests(args)
        ids = {str(r.get("id")): r for r in requests}
        ids.update({str(r.get("requestId")): r for r in requests})
        left = ids.get(str(args.left))
        right = ids.get(str(args.right))
        if not left or not right:
            return fail(
                "network.diff",
                "request_pair_not_found",
                error_class="request_pair_not_found",
                recovery="agent-browser-cli network list --compact",
                compact=args.compact,
            )
        data = {
            "left": {"id": left.get("id"), "url": left.get("url")},
            "right": {"id": right.get("id"), "url": right.get("url")},
            "query": _diff_maps(_query_map(left.get("url") or ""), _query_map(right.get("url") or "")),
            "headers": _diff_maps(_header_map(left.get("headers") or {}), _header_map(right.get("headers") or {})),
        }
        return emit(make(True, "network.diff", "requests diffed", data=data), compact=args.compact)
    if action == "body":
        params = json.loads(getattr(args, "params_json", "{}") or "{}")
        result = cdp_session.command(args.target_id, "Network.getResponseBody", params, port=args.session_port)
        return emit(
            make(
                bool(result.get("ok")),
                "network.body",
                "response body fetched" if result.get("ok") else "response body fetch failed",
                data=result,
            ),
            compact=args.compact,
        )
    if action == "command":
        params = json.loads(getattr(args, "params_json", "{}") or "{}")
        result = cdp_session.command(args.target_id, args.method, params, port=args.session_port)
        return emit(make(bool(result.get("ok")), "network.command", args.method, data=result), compact=args.compact)
    raise RuntimeError(f"unsupported network command: {action}")
