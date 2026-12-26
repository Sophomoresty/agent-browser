from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
from pathlib import Path

from agent_browser import runtime_daemon


def _wait_for_socket(path, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.01)
    raise AssertionError(f"runtime socket was not created: {path}")


def test_runtime_server_handles_ping_and_commands():
    path = Path(f"/tmp/agent-browser-runtime-{os.getpid()}.sock")
    server = runtime_daemon._Server(
        path,
        runtime_daemon._Handler,
        lambda argv: {"ok": True, "code": 0, "argv": argv},
    )
    server.timeout = 0.05
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            server.handle_request()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(str(path))
            sock.sendall(b'{"ping":true}\n')
            assert json.loads(sock.makefile("rb").readline())["ok"] is True
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(str(path))
            sock.sendall(b'{"argv":["go","https://example.com"]}\n')
            assert json.loads(sock.makefile("rb").readline())["argv"] == ["go", "https://example.com"]
    finally:
        stop.set()
        thread.join(timeout=1)
        server.server_close()
        path.unlink(missing_ok=True)


def test_runtime_server_exits_when_state_parent_is_removed(monkeypatch):
    state = Path(f"/tmp/agent-browser-runtime-state-{os.getpid()}")
    shutil.rmtree(state, ignore_errors=True)
    state.mkdir()
    path = state / "runtime.sock"
    monkeypatch.setattr(runtime_daemon, "RUNTIME_IDLE_SHUTDOWN", 30.0)
    thread = threading.Thread(target=runtime_daemon.run_server, args=(str(path),), daemon=True)
    thread.start()
    _wait_for_socket(path)
    shutil.rmtree(state)
    thread.join(timeout=2)
    assert not thread.is_alive()
