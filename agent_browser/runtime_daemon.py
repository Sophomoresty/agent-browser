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
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from .config import RUNTIME_IDLE_SHUTDOWN, SESSION_ID, STATE_DIR

MAX_MESSAGE = 8 << 20


class RuntimeCwdError(RuntimeError):
    """The caller's working directory was unavailable before execution."""


class RuntimeLockError(RuntimeError):
    """The session could not be serialized. Nothing was dispatched."""


def socket_path(session_id: str = SESSION_ID, state_dir: Path = STATE_DIR) -> Path:
    digest = hashlib.sha256(session_id.encode("utf-8", errors="replace")).hexdigest()[:20]
    return state_dir / f"runtime-{digest}.sock"


def _json_line(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _read_response(sock: socket.socket) -> dict[str, Any]:
    with sock.makefile("rb") as stream:
        raw = stream.readline(MAX_MESSAGE + 1)
    if not raw.endswith(b"\n") or len(raw) > MAX_MESSAGE:
        raise RuntimeError("invalid Agent Browser runtime response")
    response = json.loads(raw)
    if isinstance(response, dict) and response.get("ok") is False and response.get("error") == "cwd_unavailable":
        raise RuntimeCwdError
    if (
        not isinstance(response, dict)
        or response.get("ok") is not True
        or type(response.get("code")) is not int
        or not 0 <= response["code"] <= 255
        or not isinstance(response.get("stdout"), str)
        or not response["stdout"]
        or not isinstance(response.get("stderr"), str)
    ):
        raise RuntimeError("invalid Agent Browser runtime response")
    return response


def _connect(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.connect(str(path))
    except BaseException:
        sock.close()
        raise
    return sock


def _same_socket(path: Path, identity: os.stat_result) -> bool:
    try:
        return stat.S_ISSOCK(identity.st_mode) and os.path.samestat(identity, path.lstat())
    except FileNotFoundError:
        return False


@contextlib.contextmanager
def _session_lock(path: Path, *, blocking: bool = True):
    import fcntl

    with path.with_suffix(".lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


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


def _connect_or_start(path: Path) -> socket.socket:
    # The caller holds the session lock. A busy server can queue a connection
    # even while it cannot answer a ping. Only a refused socket is stale.
    try:
        identity = path.lstat()
    except FileNotFoundError:
        identity = None
    # Try the actual address even when the socket is missing. Python
    # rejects overlong Unix paths here, before we launch a doomed daemon.
    try:
        return _connect(path)
    except FileNotFoundError:
        pass
    except ConnectionRefusedError:
        if identity is None or not _same_socket(path, identity):
            raise
        path.unlink()
    _start(path)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            return _connect(path)
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.03)
    raise RuntimeError("Agent Browser runtime did not become ready")


def dispatch(argv: list[str], path: Path = socket_path()) -> dict[str, Any]:
    try:
        cwd = os.getcwd()
    except OSError as exc:
        raise RuntimeCwdError from exc
    request = _json_line({"argv": argv, "cwd": cwd})
    with contextlib.ExitStack() as stack:
        try:
            path = path.absolute()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            stack.enter_context(_session_lock(path))
        except (OSError, ValueError, ImportError) as exc:
            raise RuntimeLockError from exc
        try:
            sock = stack.enter_context(_connect_or_start(path))
        except (OSError, RuntimeError, ValueError):
            # No command bytes have been sent. Run locally while still
            # holding the session lock, including for overlong socket paths.
            return _run_cli(argv)
        # Even a failed sendall may have delivered the request. Keep the lock
        # through the reply and let the command enforce its own timeouts.
        sock.sendall(request)
        return _read_response(sock)


def _run_cli(argv: list[str]) -> dict[str, Any]:
    from . import cli
    from .envelope import set_emit_globals

    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = int(cli.main(argv) or 0)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 1
        except Exception as exc:  # pragma: no cover - final safety boundary
            raise RuntimeError("command_unconfirmed") from exc
        finally:
            # Early parse errors and runtime failures must not inherit --jq,
            # --max-output or content boundaries from a previous command.
            set_emit_globals()
    return {"ok": True, "code": code, "stdout": stdout.getvalue(), "stderr": stderr.getvalue()}


class _Server(socketserver.UnixStreamServer):
    allow_reuse_address = True

    def __init__(
        self, path: Path, handler: type[socketserver.StreamRequestHandler], execute: Callable[[list[str]], dict]
    ):
        super().__init__(str(path), handler)
        self.identity = path.lstat()
        os.chmod(path, 0o600)
        self.last_request = time.monotonic()
        self.execute = execute

    def run_command(self, argv: list[str], cwd: object) -> dict:
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return {"ok": False, "error": "cwd_unavailable"}
        # UnixStreamServer runs one command at a time. Limit process-global
        # directory changes to that command, including on errors and exits.
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(contextlib.chdir(cwd))
            except (OSError, ValueError):
                return {"ok": False, "error": "cwd_unavailable"}
            if "PWD" in os.environ:
                stack.callback(os.environ.__setitem__, "PWD", os.environ["PWD"])
            else:
                stack.callback(os.environ.pop, "PWD", None)
            os.environ["PWD"] = cwd
            return self.execute(argv)


class _Handler(socketserver.StreamRequestHandler):
    # Only bound socket I/O. Command execution may take much longer.
    timeout = 5

    def handle(self) -> None:
        server = cast("_Server", self.server)
        raw = self.rfile.readline(MAX_MESSAGE + 1)
        if not raw.endswith(b"\n") or len(raw) > MAX_MESSAGE:
            return
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError("request must be an object")
            if request.get("ping") is True:
                response = {"ok": True}
            else:
                argv = request.get("argv")
                if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
                    raise ValueError("argv must be a string list")
                response = server.run_command(argv, request.get("cwd"))
        except (ValueError, TypeError, RuntimeError) as exc:
            response = {"ok": False, "error": str(exc)}
        try:
            self.wfile.write(_json_line(response))
            self.wfile.flush()
        except ConnectionError:
            pass
        finally:
            server.last_request = time.monotonic()


def run_server(path_text: str) -> None:
    path = Path(path_text).absolute()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with _Server(path, _Handler, _run_cli) as server:
            server.timeout = 1
            while _same_socket(path, server.identity):
                server.handle_request()
                if RUNTIME_IDLE_SHUTDOWN <= 0 or time.monotonic() - server.last_request < RUNTIME_IDLE_SHUTDOWN:
                    continue
                # Never exit between a client's connect and its request.
                try:
                    with _session_lock(path, blocking=False):
                        if _same_socket(path, server.identity):
                            path.unlink(missing_ok=True)
                        break
                except BlockingIOError:
                    continue
                except FileNotFoundError:
                    break
    finally:
        from .transport import close_pages

        close_pages()
