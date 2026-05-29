"""CDP WebSocket transport — persistent connection, thread-isolated event loop."""
from __future__ import annotations

import asyncio
import itertools
import json
import threading
from collections.abc import Callable
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed


class WsTransport:
    """Thread-isolated WebSocket transport to Chrome CDP.

    Runs an asyncio event loop in a daemon thread. All public methods are
    synchronous and safe to call from any thread (including the main thread
    which may already be running an event loop elsewhere).
    """

    def __init__(self, ws_url: str, *, connect_timeout: float = 5.0):
        self._ws_url = ws_url
        self._connect_timeout = connect_timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ws: Any = None
        self._msg_id_counter = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._subscribers: dict[str, list[Callable]] = {}
        self._connected = threading.Event()
        self._closed = False
        self._start()

    def _start(self):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        if not self._connected.wait(timeout=self._connect_timeout):
            raise ConnectionError(f"Failed to connect to {self._ws_url} within {self._connect_timeout}s")

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._connect_and_listen())

    async def _connect_and_listen(self):
        try:
            self._ws = await websockets.connect(
                self._ws_url,
                max_size=100 * 1024 * 1024,
                ping_interval=20,
                ping_timeout=10,
                close_timeout=5,
            )
            self._connected.set()
            await self._listen()
        except Exception:
            self._connected.set()

    async def _listen(self):
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                msg_id = msg.get("id")
                if msg_id is not None and msg_id in self._pending:
                    self._pending[msg_id].set_result(msg)
                elif "method" in msg:
                    method = msg["method"]
                    if method in self._subscribers:
                        for cb in self._subscribers[method]:
                            try:
                                cb(msg)
                            except Exception:
                                pass
        except ConnectionClosed:
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("WebSocket closed"))
            self._pending.clear()

    def command(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 10.0) -> dict[str, Any]:
        if self._closed or not self._ws:
            return {"ok": False, "error": "transport_closed"}
        future = asyncio.run_coroutine_threadsafe(
            self._send_command(method, params or {}), self._loop
        )
        try:
            result = future.result(timeout=timeout)
            if "error" in result:
                return {"ok": False, "error": result["error"], "response": result}
            return {"ok": True, "response": result}
        except TimeoutError:
            return {"ok": False, "error": "timeout"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def _send_command(self, method: str, params: dict) -> dict:
        msg_id = next(self._msg_id_counter)
        future = self._loop.create_future()
        self._pending[msg_id] = future
        payload = json.dumps({"id": msg_id, "method": method, "params": params})
        await self._ws.send(payload)
        return await future

    def subscribe(self, event: str, callback: Callable[[dict], None]):
        if event not in self._subscribers:
            self._subscribers[event] = []
        self._subscribers[event].append(callback)

    def unsubscribe(self, event: str, callback: Callable[[dict], None]):
        if event in self._subscribers:
            self._subscribers[event] = [cb for cb in self._subscribers[event] if cb is not callback]

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._ws and self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._ws.close(), self._loop)
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    @property
    def connected(self) -> bool:
        return self._connected.is_set() and not self._closed and self._ws is not None


class WsTransportPool:
    """Pool of WsTransport instances keyed by target ID."""

    def __init__(self, chrome_port: int = 19221):
        self._chrome_port = chrome_port
        self._transports: dict[str, WsTransport] = {}
        self._lock = threading.Lock()

    def get(self, target_id: str, ws_url: str | None = None) -> WsTransport:
        with self._lock:
            if target_id in self._transports and self._transports[target_id].connected:
                return self._transports[target_id]
            if not ws_url:
                ws_url = self._resolve_ws_url(target_id)
            transport = WsTransport(ws_url)
            self._transports[target_id] = transport
            return transport

    def release(self, target_id: str):
        with self._lock:
            t = self._transports.pop(target_id, None)
            if t:
                t.close()

    def close_all(self):
        with self._lock:
            for t in self._transports.values():
                t.close()
            self._transports.clear()

    def _resolve_ws_url(self, target_id: str) -> str:
        import urllib.request
        try:
            data = json.loads(urllib.request.urlopen(
                f"http://127.0.0.1:{self._chrome_port}/json/list", timeout=3
            ).read())
        except Exception as exc:
            raise ConnectionError(f"Cannot reach Chrome on port {self._chrome_port}: {exc}")
        for tab in data:
            if tab.get("id") == target_id:
                return tab["webSocketDebuggerUrl"]
        raise ValueError(f"Target {target_id} not found")


_pools: dict[int, WsTransportPool] = {}
_pools_lock = threading.Lock()


def get_pool(chrome_port: int = 19221) -> WsTransportPool:
    with _pools_lock:
        if chrome_port not in _pools:
            _pools[chrome_port] = WsTransportPool(chrome_port)
        return _pools[chrome_port]


def ws_cdp_call(target_id: str, method: str, params: dict | None = None, *,
                chrome_port: int = 19221, timeout: float = 10.0) -> dict[str, Any]:
    pool = get_pool(chrome_port)
    try:
        transport = pool.get(target_id)
        return transport.command(method, params, timeout=timeout)
    except (ConnectionError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
