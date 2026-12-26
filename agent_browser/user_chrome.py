"""Agent Browser user Chrome client and profile selection. No browser launch or fallback."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from .config import SESSION_ID, STATE_DIR

_runtime_home = Path(os.environ.get("AGENT_BROWSER_USER_CHROME_HOME", str(Path.home() / ".agent-browser"))).expanduser()
_runtime_candidate = _runtime_home / "runtime/client.py" if _runtime_home else Path()
CLIENT = (
    Path(os.environ["AGENT_BROWSER_USER_CHROME_RUNTIME"]) / "client.py"
    if os.environ.get("AGENT_BROWSER_USER_CHROME_RUNTIME")
    else _runtime_candidate
    if _runtime_candidate.is_file()
    else Path.home() / ".agent-browser/runtime/client.py"
)
SESSION = "agent-browser-" + hashlib.sha256(f"{STATE_DIR.resolve()}\0{SESSION_ID}".encode()).hexdigest()[:32]


class UserError(RuntimeError):
    def __init__(self, code: str, stage: str, **details):
        self.code = code
        self.stage = stage
        self.details = details
        super().__init__(code)


@lru_cache(maxsize=1)
def _client():
    if not CLIENT.is_file():
        raise UserError("bridge_missing", "runtime")
    spec = importlib.util.spec_from_file_location("_agent_browser_user_chrome", CLIENT)
    if not spec or not spec.loader:
        raise UserError("runtime_invalid", "runtime")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        bridge = module.bridge
        if not bridge.VERSION.startswith("3.") or not hasattr(bridge, "ensure_broker"):
            raise UserError("runtime_incompatible", "runtime")
        # This SDK instance belongs only to Agent Browser. The extension runs the broker.
        # Connect once, without the SDK's implicit spawn/log write on a failed probe.
        if not bridge.SOCKET.is_socket():
            raise UserError("broker_offline", "runtime")
        bridge.ensure_broker = lambda: None
        return module.BrowserClient(SESSION)
    except (AttributeError, ImportError, OSError, SyntaxError) as exc:
        raise UserError("runtime_invalid", "runtime") from exc


def call(method: str, **args) -> dict:
    """Use the installed SDK's schemas and MCP media handling. Never replay an RPC."""
    try:
        result = _client().call("browser_" + method, args)
    except UserError:
        raise
    except TimeoutError as exc:
        raise UserError("timeout", method) from exc
    except (FileNotFoundError, ConnectionRefusedError) as exc:
        raise UserError("broker_offline", method) from exc
    except Exception as exc:
        # Messages may contain a page's text, parameters or JavaScript exceptions.
        code = str(getattr(exc, "code", "bridge_failed"))
        raise UserError(code.lower() if re.fullmatch(r"[A-Z_]{2,48}", code) else "bridge_failed", method) from exc
    if not isinstance(result, dict) or result.get("isError"):
        raise UserError("bridge_failed", method)
    if method == "screenshot":
        try:
            image, context = result["content"]
            if image["type"] == "image" and image["mimeType"] == "image/png":
                metadata = json.loads(context["text"])
                if isinstance(metadata, dict) and metadata.get("ok", True) is True:
                    return {**metadata, "image": image["data"]}
        except (ValueError, TypeError, KeyError):
            pass
        raise UserError("invalid_image", method)
    data = result.get("structuredContent")
    if not isinstance(data, dict) or data.get("ok", True) is not True or data.get("error"):
        raise UserError("invalid_reply", method)
    return data


def fields(item: dict, *keys: str) -> dict:
    return {key: item[key] for key in keys if item.get(key) is not None}


def profiles() -> list[dict]:
    rows = call("profiles").get("profiles")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip() for row in rows
    ):
        raise UserError("invalid_profiles", "profiles")
    return [fields(p, "id", "name", "version", "connected", "paused", "tabCount") for p in rows]


def ready(row: dict) -> bool:
    return row.get("connected") is True and row.get("paused") is False


def select_profile(rows: list[dict], requested: str | None) -> str:
    if requested is None:
        candidates = [p for p in rows if ready(p)]
    else:
        candidates = [p for p in rows if p["id"] == requested] or [p for p in rows if p.get("name") == requested]
    if len(candidates) != 1:
        code = "profile_required" if candidates else "profile_not_found" if requested else "no_profile"
        raise UserError(code, "profiles", profiles=rows)
    profile = candidates[0]
    if not ready(profile):
        raise UserError("profile_paused" if profile.get("paused") else "profile_offline", "profiles", profiles=rows)
    return profile["id"]


def valid_url(url: str) -> bool:
    try:
        p = urlsplit(url)
        return bool(
            p.scheme in ("http", "https")
            and p.hostname
            and p.username is None
            and p.password is None
            and not any(c in url for c in "\r\n\t\\")
        )
    except (TypeError, ValueError):
        return False


def tabs(pid: str) -> dict[int, dict]:
    rows = call("tabs", profileId=pid).get("tabs")
    by_id: dict[int, dict] = {}
    if not isinstance(rows, list):
        raise UserError("invalid_tabs", "tabs")
    for row in rows:
        tid = row.get("id") if isinstance(row, dict) else None
        if type(tid) is not int or tid < 1 or tid in by_id or not isinstance(row.get("url"), str):
            raise UserError("invalid_tabs", "tabs")
        by_id[tid] = row
    return by_id


def owned(row: dict) -> bool:
    return row.get("sessionId") == SESSION and row.get("owned") is True


def public_tabs(rows: dict[int, dict]) -> list[dict]:
    return [
        {
            "tabId": tid,
            "targetId": str(tid),
            "owned": owned(row),
            "busy": bool(row.get("owned")) and not owned(row),
            **fields(row, "title", "url", "windowId", "active", "pinned", "status"),
        }
        for tid, row in rows.items()
    ]


def url_digest(url: str) -> str:
    """Persist only the sentinel. A signed URL may contain private query parameters."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def check_target(row: dict | None, lease: dict, *, release: bool = False) -> str:
    if not row:
        raise UserError("tab_gone", "target")
    if not owned(row):
        raise UserError("tab_busy" if row.get("owned") else "lease_required", "target")
    if not release:
        if url_digest(row["url"]) != lease.get("urlDigest"):
            raise UserError("url_changed", "target")
        if row.get("active") and not lease.get("allowActive"):
            raise UserError("user_active_tab", "target")
    return row["url"]


def open_tab(pid: str, args, pinned: str | None, lease: dict) -> dict:
    tid = int(pinned) if pinned else None
    # The extension breaks URL ties by tab ID. Never let that pick a user's page.
    params = {"profileId": pid, "url": args.url, "reuse": "never"}
    if tid is not None:
        row = tabs(pid).get(tid)
        if not row:
            raise UserError("tab_gone", "open")
        if not args.tab:
            check_target(row, lease)
        if row.get("owned") and not owned(row):
            raise UserError("tab_busy", "open")
        if row.get("active") and not args.active:
            raise UserError("user_active_tab", "open")
        if args.active and not row.get("active"):
            raise UserError("not_active", "open")
        navigate = getattr(args, "allow_user_navigation", False)
        if args.url != row["url"] and not navigate:
            raise UserError("user_tab_protected", "open")
        params.update(tabId=tid, allowActive=args.active, allowUserNavigation=navigate)
    result = call("open", **params)
    if tid is None and result.get("created") is not True:
        raise UserError("acquire_unconfirmed", "open")
    return result


def record_lease(leases: dict, result: dict, pinned: str | None = None, active: bool = False) -> int:
    tid = result.get("id", result.get("tabId"))
    url = result.get("expectedUrl")
    if (
        type(tid) is not int
        or tid <= 0
        or result.get("tabId", tid) != tid
        or (pinned and (int(pinned) != tid or result.get("created")))
        or result.get("sessionId") != SESSION
        or type(result.get("created")) is not bool
        or result.get("reused") is not (not result["created"])
        or not isinstance(url, str)
        or not valid_url(url)
        or url != result.get("url")
    ):
        raise UserError("acquire_unconfirmed", "open")
    previous = leases.get(str(tid), {})
    leases[str(tid)] = {
        "urlDigest": url_digest(url),
        "created": result["created"] or bool(previous.get("created")),
        "allowActive": active,
        "refs": {},
    }
    return tid


def release_tab(pid: str, tid: int, lease: dict, close: bool) -> dict:
    before = tabs(pid).get(tid)
    # tabs excludes non-web pages. Even if the page vanished, ask the broker
    # whether our specific lease remains before forgetting it locally.
    reconcile = (
        bool(lease) and not close and (before is None or not before.get("owned") and not before.get("sessionId"))
    )
    if not reconcile:
        check_target(before, lease, release=True)
    if close and (
        not lease.get("created")
        or not before
        or any(before.get(k) for k in ("active", "pinned", "audible"))
        or url_digest(before["url"]) != lease.get("urlDigest")
    ):
        raise UserError("close_protected", "release")
    # The release schema deliberately has no expectedUrl. Ownership remains mandatory.
    result = call("release", profileId=pid, tabId=tid, closeCreated=close)
    if any(type(result.get(k)) is not int for k in ("released", "closed")):
        raise UserError("release_unconfirmed", "release")
    # In 3.0.1 tabs.onRemoved may delete the lease before releaseTab counts it.
    # Accept that race only with a positive close ACK and an independent absence check.
    if result["closed"] != int(close) or result["released"] not in ((0, 1) if close or reconcile else (1,)):
        raise UserError("release_unconfirmed", "release", **fields(result, "released", "closed"))
    after = tabs(pid).get(tid)
    if after and (close or after.get("sessionId") == SESSION):
        raise UserError("release_unconfirmed", "verify_release")
    proof = {**fields(result, "released", "closed"), "verified": True}
    if reconcile and not result["released"]:
        proof["alreadyReleased"] = True
    return proof
