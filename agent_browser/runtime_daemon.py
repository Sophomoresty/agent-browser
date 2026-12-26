"""Resident local command runtime for the Agent Browser CLI.

The command contract stays one JSON line per CLI invocation. A small client
process forwards browser commands to one per-session daemon, which keeps the
Python modules and CDP sockets warm. The daemon is deliberately local-only and
exits after an idle period so it cannot become a second browser lifetime.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import socket
import socketserver
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from .config import RUNTIME_IDLE_SHUTDOWN, SESSION_ID, STATE_DIR

MAX_MESSAGE = 8 << 20


def socket_path(session_id: str = SESSION_ID, state_dir: Path = STATE_DIR) -> Path:
    digest = hashlib.sha256(session_id.encode("utf-8", errors="replace")).hexdigest()[:20]
    return state_dir / f"runtime-{digest}.sock"


def _json_line(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _read_response(sock: socket.socket) -> dict[str, Any]:
    stream = sock.makefile("rb")
    raw = stream.readline(MAX_MESSAGE + 1)
    if not raw or len(raw) > MAX_MESSAGE:
        raise RuntimeError("invalid Agent Browser runtime response")
    response = json.loads(raw)
    if not isinstance(response, dict):
        raise RuntimeError("invalid Agent Browser runtime response")
    return response


def _connect(path: Path, timeout: float = 0.4) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(timeout)
    sock.connect(str(path))
    return sock


def _ping(path: Path) -> bool:
    try:
        with _connect(path) as sock:
            sock.sendall(_json_line({"ping": True}))
            return bool(_read_response(sock).get("ok"))
    except (OSError, RuntimeError, ValueError):
        return False


def _start(path: Path) -> None:
    root = Path(__file__).resolve().parent.parent
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from agent_browser.runtime_daemon import run_server; run_server(sys.argv[2])"
    )
    env = os.environ.copy()
    env["AB_RUNTIME_DAEMON"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", bootstrap, str(root), str(path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(root),
        env=env,
        start_new_session=True,
        close_fds=True,
    )


def ensure_running(path: Path = socket_path()) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _ping(path):
        return
    path.unlink(missing_ok=True)
    lock_path = path.with_suffix(".lock")
    lock = None
    try:
        import fcntl

        lock = lock_path.open("a+")
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not _ping(path):
            _start(path)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if _ping(path):
                return
            time.sleep(0.03)
        raise RuntimeError("Agent Browser runtime did not become ready")
    finally:
        if lock is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            finally:
                lock.close()


def dispatch(argv: list[str], path: Path = socket_path()) -> dict[str, Any]:
    ensure_running(path)
    with _connect(path, timeout=5) as sock:
        sock.sendall(_json_line({"argv": argv}))
        response = _read_response(sock)
    if response.get("ok") is not True:
        raise RuntimeError(str(response.get("error") or "Agent Browser runtime failed"))
    return response


def _run_cli(argv: list[str]) -> dict[str, Any]:
    from . import cli

    stdout = io.StringIO()
    stderr = io.StringIO()
    code = 1
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = int(cli.main(argv) or 0)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 1
        except Exception as exc:  # pragma: no cover - final safety boundary
            stderr.write(f"Agent Browser runtime error: {exc}\n")
    return {"ok": True, "code": code, "stdout": stdout.getvalue(), "stderr": stderr.getvalue()}


class _Server(socketserver.UnixStreamServer):
    allow_reuse_address = True

    def __init__(
        self, path: Path, handler: type[socketserver.StreamRequestHandler], execute: Callable[[list[str]], dict]
    ):
        path.unlink(missing_ok=True)
        super().__init__(str(path), handler)
        os.chmod(path, 0o600)
        self.last_request = time.monotonic()
        self.path = path
        self.execute = execute


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        server = cast("_Server", self.server)
        raw = self.rfile.readline(MAX_MESSAGE + 1)
        if not raw or len(raw) > MAX_MESSAGE:
            return
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError("request must be an object")
            server.last_request = time.monotonic()
            if request.get("ping") is True:
                response = {"ok": True}
            else:
                argv = request.get("argv")
                if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
                    raise ValueError("argv must be a string list")
                response = server.execute(argv)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            response = {"ok": False, "error": str(exc)}
        self.wfile.write(_json_line(response))
        self.wfile.flush()


def run_server(path_text: str) -> None:
    path = Path(path_text)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    server = _Server(path, _Handler, _run_cli)
    server.timeout = 1
    try:
        while True:
            server.handle_request()
            if not path.parent.exists():
                break
            if RUNTIME_IDLE_SHUTDOWN > 0 and time.monotonic() - server.last_request >= RUNTIME_IDLE_SHUTDOWN:
                break
    finally:
        try:
            from .transport import close_pages

            close_pages()
        finally:
            server.server_close()
            path.unlink(missing_ok=True)
