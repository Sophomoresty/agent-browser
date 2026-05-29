"""Unix socket daemon mode for reduced startup latency."""

from __future__ import annotations

import json
import os
import signal
import socket
import sys
import time
from typing import Any

from agent_browser.config import STATE_DIR

SOCKET_PATH = STATE_DIR / "daemon.sock"
PID_FILE = STATE_DIR / "daemon.pid"
IDLE_TIMEOUT_MS = int(os.environ.get("AGENT_BROWSER_IDLE_TIMEOUT_MS", "300000"))


def _is_daemon_running() -> bool:
    if not PID_FILE.exists():
        return False
    try:
        pid = int(PID_FILE.read_text().strip())
        os.kill(pid, 0)
        return True
    except (ValueError, ProcessLookupError, PermissionError):
        PID_FILE.unlink(missing_ok=True)
        return False


def daemon_status() -> dict[str, Any]:
    running = _is_daemon_running()
    pid = None
    if running:
        try:
            pid = int(PID_FILE.read_text().strip())
        except Exception:
            pass
    return {
        "running": running,
        "pid": pid,
        "socket": str(SOCKET_PATH),
        "idle_timeout_ms": IDLE_TIMEOUT_MS,
    }


def send_to_daemon(command: list[str]) -> dict[str, Any] | None:
    if not SOCKET_PATH.exists():
        return None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(30.0)
        sock.connect(str(SOCKET_PATH))
        payload = json.dumps({"argv": command}).encode("utf-8")
        sock.sendall(len(payload).to_bytes(4, "big") + payload)
        header = sock.recv(4)
        if len(header) < 4:
            return None
        length = int.from_bytes(header, "big")
        chunks = []
        remaining = length
        while remaining > 0:
            chunk = sock.recv(min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        sock.close()
        return json.loads(b"".join(chunks).decode("utf-8"))
    except Exception:
        return None


def start_daemon() -> dict[str, Any]:
    if _is_daemon_running():
        return {"ok": True, "status": "already_running", **daemon_status()}

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SOCKET_PATH.unlink(missing_ok=True)

    pid = os.fork()
    if pid > 0:
        time.sleep(0.3)
        return {"ok": True, "status": "started", "pid": pid}

    os.setsid()
    sys.stdin.close()

    PID_FILE.write_text(str(os.getpid()))

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(SOCKET_PATH))
    server.listen(5)
    server.settimeout(IDLE_TIMEOUT_MS / 1000.0)

    def cleanup(signum, frame):
        SOCKET_PATH.unlink(missing_ok=True)
        PID_FILE.unlink(missing_ok=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, cleanup)
    signal.signal(signal.SIGINT, cleanup)

    try:
        while True:
            try:
                conn, _ = server.accept()
            except TimeoutError:
                break

            try:
                header = conn.recv(4)
                if len(header) < 4:
                    conn.close()
                    continue
                length = int.from_bytes(header, "big")
                data = conn.recv(length)
                request = json.loads(data.decode("utf-8"))
                argv = request.get("argv", [])

                import io
                from contextlib import redirect_stderr, redirect_stdout

                from agent_browser.cli import main

                buf = io.StringIO()
                with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                    try:
                        ret = main(argv)
                    except SystemExit as e:
                        ret = e.code or 0

                output = buf.getvalue()
                response = json.dumps({"exit_code": ret, "output": output}).encode("utf-8")
                conn.sendall(len(response).to_bytes(4, "big") + response)
            except Exception:
                pass
            finally:
                conn.close()
    finally:
        cleanup(None, None)

    return {"ok": True}


def stop_daemon() -> dict[str, Any]:
    if not _is_daemon_running():
        return {"ok": True, "status": "not_running"}
    try:
        pid = int(PID_FILE.read_text().strip())
        os.kill(pid, signal.SIGTERM)
        time.sleep(0.5)
        PID_FILE.unlink(missing_ok=True)
        SOCKET_PATH.unlink(missing_ok=True)
        return {"ok": True, "status": "stopped", "pid": pid}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
