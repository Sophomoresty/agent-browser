"""CDP WebSocket session management — event recording, domain enable, Fetch intercept."""

from __future__ import annotations

import threading
import time

from agent_browser.transport import WsTransport, get_pool


class CdpSession:
    """Manages a CDP session on a specific target with domain enables and event recording."""

    def __init__(self, target_id: str, transport: WsTransport):
        self.target_id = target_id
        self._transport = transport
        self._enabled_domains: set[str] = set()
        self._events: list[dict] = []
        self._event_limit = 500
        self._recording = False
        self._fetch_intercept_active = False
        self._lock = threading.Lock()

    def enable(self, domain: str, params: dict | None = None) -> dict:
        result = self._transport.command(f"{domain}.enable", params or {})
        if result.get("ok"):
            self._enabled_domains.add(domain)
        return result

    def disable(self, domain: str) -> dict:
        result = self._transport.command(f"{domain}.disable")
        self._enabled_domains.discard(domain)
        return result

    def command(self, method: str, params: dict | None = None, *, timeout: float = 10.0) -> dict:
        return self._transport.command(method, params, timeout=timeout)

    def evaluate(self, expression: str, *, timeout: float = 10.0, await_promise: bool = True) -> dict:
        result = self.command(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": True,
            },
            timeout=timeout,
        )
        if not result.get("ok"):
            return result
        resp = result.get("response", {}).get("result", {})
        inner = resp.get("result", {})
        return {"ok": True, "value": inner.get("value"), "type": inner.get("type")}

    def start_recording(self, filter_keyword: str | None = None):
        self._recording = True
        self._events.clear()
        self._filter = filter_keyword

        def on_request(msg):
            if not self._recording:
                return
            params = msg.get("params", {})
            url = params.get("request", {}).get("url", "")
            if self._filter and self._filter not in url:
                return
            with self._lock:
                if len(self._events) < self._event_limit:
                    self._events.append(
                        {
                            "type": "request",
                            "url": url,
                            "method": params.get("request", {}).get("method"),
                            "requestId": params.get("requestId"),
                            "timestamp": time.time(),
                        }
                    )

        def on_response(msg):
            if not self._recording:
                return
            params = msg.get("params", {})
            url = params.get("response", {}).get("url", "")
            if self._filter and self._filter not in url:
                return
            with self._lock:
                if len(self._events) < self._event_limit:
                    self._events.append(
                        {
                            "type": "response",
                            "url": url,
                            "status": params.get("response", {}).get("status"),
                            "requestId": params.get("requestId"),
                            "timestamp": time.time(),
                        }
                    )

        self.enable("Network")
        self._transport.subscribe("Network.requestWillBeSent", on_request)
        self._transport.subscribe("Network.responseReceived", on_response)
        self._on_request_cb = on_request
        self._on_response_cb = on_response

    def stop_recording(self) -> list[dict]:
        self._recording = False
        if hasattr(self, "_on_request_cb"):
            self._transport.unsubscribe("Network.requestWillBeSent", self._on_request_cb)
        if hasattr(self, "_on_response_cb"):
            self._transport.unsubscribe("Network.responseReceived", self._on_response_cb)
        with self._lock:
            return list(self._events)

    def get_response_body(self, request_id: str) -> dict:
        result = self.command("Network.getResponseBody", {"requestId": request_id})
        if not result.get("ok"):
            return result
        resp = result.get("response", {}).get("result", {})
        return {"ok": True, "body": resp.get("body", ""), "base64Encoded": resp.get("base64Encoded", False)}

    def enable_fetch_intercept(self, patterns: list[dict] | None = None):
        if patterns is None:
            patterns = [{"urlPattern": "*"}]
        self.enable("Fetch", {"patterns": patterns, "handleAuthRequests": False})
        self._fetch_intercept_active = True

        def auto_continue(msg):
            req_id = msg.get("params", {}).get("requestId")
            if req_id:
                self._transport.command("Fetch.continueRequest", {"requestId": req_id})

        self._transport.subscribe("Fetch.requestPaused", auto_continue)
        self._fetch_auto_continue_cb = auto_continue

    def disable_fetch_intercept(self):
        if self._fetch_intercept_active:
            self._transport.unsubscribe("Fetch.requestPaused", self._fetch_auto_continue_cb)
            self.disable("Fetch")
            self._fetch_intercept_active = False

    def navigate(self, url: str, *, timeout: float = 15.0) -> dict:
        result = self.command("Page.navigate", {"url": url}, timeout=timeout)
        if not result.get("ok"):
            return result
        frame_id = result.get("response", {}).get("result", {}).get("frameId")
        return {"ok": True, "frameId": frame_id}

    def wait_load(self, timeout: float = 15.0) -> bool:
        loaded = threading.Event()

        def on_load(msg):
            loaded.set()

        self._transport.subscribe("Page.loadEventFired", on_load)
        self.enable("Page")
        result = loaded.wait(timeout=timeout)
        self._transport.unsubscribe("Page.loadEventFired", on_load)
        return result

    def close(self):
        for domain in list(self._enabled_domains):
            self.disable(domain)
        if self._fetch_intercept_active:
            self.disable_fetch_intercept()


class SessionRegistry:
    """Registry of active CdpSession instances."""

    def __init__(self, chrome_port: int = 19221):
        self._chrome_port = chrome_port
        self._sessions: dict[str, CdpSession] = {}

    def get_or_create(self, target_id: str) -> CdpSession:
        if target_id in self._sessions:
            return self._sessions[target_id]
        pool = get_pool(self._chrome_port)
        transport = pool.get(target_id)
        session = CdpSession(target_id, transport)
        self._sessions[target_id] = session
        return session

    def release(self, target_id: str):
        session = self._sessions.pop(target_id, None)
        if session:
            session.close()
        pool = get_pool(self._chrome_port)
        pool.release(target_id)

    def close_all(self):
        for session in self._sessions.values():
            session.close()
        self._sessions.clear()
        get_pool(self._chrome_port).close_all()
