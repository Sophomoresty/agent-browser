"""Synchronous CDP per CLI invocation, one page socket per thread, port and target."""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from typing import Any

from .context_store import ContextError

_local = threading.local()


class Connection:
    """One synchronous CDP connection. A missing reply never causes a replay."""

    def __init__(self, port: int, browser_id: str):
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect

        self.seq = 0
        try:
            self.ws = connect(f"ws://127.0.0.1:{port}{browser_id}", open_timeout=3, close_timeout=1, max_size=100 << 20)
        except (OSError, WebSocketException, ValueError) as exc:
            raise ContextError("context_connection_failed", port=port) from exc

    def close(self):
        self.ws.close()

    def request(self, method: str, params: dict, timeout: float) -> dict:
        from websockets.exceptions import WebSocketException

        self.seq += 1
        try:
            self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params}))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                reply = json.loads(self.ws.recv(timeout=max(0, deadline - time.monotonic())))
                if not isinstance(reply, dict):
                    break
                if reply.get("id") == self.seq:
                    if isinstance(reply.get("result"), dict) or "error" in reply:
                        return reply
                    break
        except (OSError, WebSocketException, ValueError, EOFError) as exc:
            raise ContextError("context_cdp_unconfirmed", method=method) from exc
        raise ContextError("context_cdp_unconfirmed", method=method)

    def call(self, method: str, *, _timeout: float = 5, **params) -> dict:
        reply = self.request(method, params, _timeout)
        if "error" in reply:
            raise ContextError("context_cdp_rejected", method=method)
        return reply["result"]


def open_page(port: int, target_id: str) -> Connection:
    if not target_id or target_id in {".", ".."}:
        raise ContextError("tab_not_found")
    return Connection(port, "/devtools/page/" + urllib.parse.quote(target_id, safe=""))


def close_pages() -> None:
    pages = getattr(_local, "pages", {})
    for page in pages.values():
        page.close()
    pages.clear()


def ws_cdp_call(
    target_id: str, method: str, params: dict | None = None, *, chrome_port: int = 19221, timeout: float = 10.0
) -> dict[str, Any]:
    if not hasattr(_local, "pages"):
        _local.pages = {}
    pages = _local.pages
    key = chrome_port, target_id
    try:
        if key not in pages:
            pages[key] = open_page(chrome_port, target_id)
        reply = pages[key].request(method, params or {}, timeout)
    except ContextError as exc:
        # Drop the failed socket. Only a later, independent command may open a
        # new one. Replaying this request could submit a form twice.
        if key in pages:
            pages.pop(key).close()
        return {"ok": False, "error": exc.code}
    if "error" in reply:
        return {"ok": False, "error": reply["error"], "response": reply}
    return {"ok": True, "response": reply}
