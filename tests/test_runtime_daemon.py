from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agent_browser import _entry, cli, runtime_daemon

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def state():
    # macOS Unix socket paths are too short for some pytest temp directories.
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ab-test-") as tmp:
        yield Path(tmp).resolve()


def _wait_for_file(path, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.01)
    raise AssertionError(f"runtime fixture did not create {path}")


def _request(path, request):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2)
        sock.connect(str(path))
        sock.sendall(runtime_daemon._json_line(request))
        with sock.makefile("rb") as stream:
            return json.loads(stream.readline())


def _wait_for_server(path, timeout=3):
    # bind() publishes the socket path before listen() can accept connections.
    # Only probe readiness with a ping. Never retry an actual command.
    deadline = time.monotonic() + timeout
    while True:
        try:
            reply = _request(path, {"ping": True})
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            if time.monotonic() >= deadline:
                raise AssertionError(f"runtime fixture did not listen on {path}") from exc
            time.sleep(0.01)
            continue
        assert reply == {"ok": True}
        return


def test_runtime_server_handles_ping_and_commands(state):
    path = state / "runtime.sock"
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
        assert _request(path, {"ping": True})["ok"] is True
        argv = ["go", "https://example.com"]
        for cwd in (None, "relative", str(state / "gone"), str(path)):
            assert _request(path, {"argv": argv, "cwd": cwd}) == {"ok": False, "error": "cwd_unavailable"}
        assert _request(path, {"argv": argv, "cwd": os.getcwd()})["argv"] == argv
    finally:
        stop.set()
        thread.join(timeout=1)
        server.server_close()
        path.unlink(missing_ok=True)


def test_runtime_server_exits_when_state_parent_is_removed(state, monkeypatch):
    path = state / "runtime.sock"
    monkeypatch.setattr(runtime_daemon, "RUNTIME_IDLE_SHUTDOWN", 30.0)
    thread = threading.Thread(target=runtime_daemon.run_server, args=(str(path),), daemon=True)
    thread.start()
    _wait_for_server(path)
    shutil.rmtree(state)
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_server_restores_cwd_after_error(state):
    original = Path.cwd()
    pwd = os.environ.get("PWD")

    def fail(argv):
        assert Path.cwd() == state
        assert os.environ["PWD"] == str(state)
        raise RuntimeError("fixture error")

    with runtime_daemon._Server(state / "test.sock", runtime_daemon._Handler, fail) as server:
        with pytest.raises(RuntimeError, match="fixture error"):
            server.run_command(["fixture"], str(state))
        assert Path.cwd() == original
        assert os.environ.get("PWD") == pwd


# Run both the entry point and the daemon in fresh Python processes. Replace
# only the command body so a direct replay is recorded just like a remote one.
_RUNNER = """
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agent_browser import _entry, cli, runtime_daemon
from agent_browser.envelope import emit, make

state = Path(os.environ["AGENT_BROWSER_STATE_DIR"])
def command(argv):
    name = argv[1]
    with (state / "calls").open("a") as log:
        print(name, os.getpid(), file=log)
    if name == "lost" and os.environ.get("AB_RUNTIME_DAEMON") == "1":
        os._exit(17)
    if name == "slow":
        time.sleep(5.2)
    if name == "abandoned":
        time.sleep(0.9)
    assert os.environ["PWD"] == os.getcwd()
    Path("result").write_text(name)
    return emit(make(True, "fixture", name, data={"pid": os.getpid(), "cwd": os.getcwd()}))

cli.main = command
if sys.argv[2] == "server":
    os.environ["AB_RUNTIME_DAEMON"] = "1"
    runtime_daemon.run_server(str(runtime_daemon.socket_path()))
else:
    if sys.argv[3] == "deleted":
        Path.cwd().rmdir()
    raise SystemExit(_entry.main(sys.argv[2:]))
"""


@pytest.fixture
def spawn(state):
    processes = []

    def start(*args, cwd=state, idle_shutdown=1):
        proc = subprocess.Popen(
            [sys.executable, "-IB", "-c", _RUNNER, str(ROOT), *args],
            cwd=cwd,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(state),
                "AB_SESSION_ID": "test",
                "AB_RUNTIME_IDLE_SHUTDOWN": str(idle_shutdown),
                "AGENT_BROWSER_STATE_DIR": str(state),
                "AGENT_BROWSER_ARTIFACT_DIR": str(state / "artifacts"),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        processes.append(proc)
        return proc

    yield start
    for proc in processes:
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=3)


def _result(proc, code=0):
    out, err = proc.communicate(timeout=12)
    assert proc.returncode == code, (out, err)
    assert len(out.splitlines()) == 1
    reply = json.loads(out)
    assert reply["schema"] == "ab.envelope.v1"
    assert reply["ok"] is (code == 0)
    return reply


def test_slow_concurrent_commands_share_one_daemon_and_use_each_callers_cwd(state, spawn):
    first, second = state / "one", state / "two with spaces"
    first.mkdir()
    second.mkdir()
    path = runtime_daemon.socket_path("test", state)
    server = spawn("server")
    _wait_for_server(path)
    slow = spawn("fixture", "slow", cwd=first)
    _wait_for_file(state / "calls")
    fast = spawn("fixture", "fast", cwd=second)
    assert _result(slow)["data"] == {"pid": server.pid, "cwd": str(first)}
    assert _result(fast)["data"] == {"pid": server.pid, "cwd": str(second)}
    assert (state / "calls").read_text().splitlines() == [f"slow {server.pid}", f"fast {server.pid}"]
    assert (first / "result").read_text() == "slow"
    assert (second / "result").read_text() == "fast"
    assert not (state / "result").exists()
    assert server.wait(timeout=4) == 0
    assert not path.exists()


def test_deleted_caller_directory_never_runs_in_daemon_directory(state, spawn):
    # A deleted cwd is rejected locally. Keep the fixture alive across both
    # client startups even when the runner takes over a second to launch them.
    server = spawn("server", idle_shutdown=0)
    _wait_for_server(runtime_daemon.socket_path("test", state))
    removed = state / "removed"
    removed.mkdir()
    reply = _result(spawn("fixture", "deleted", cwd=removed), code=1)
    assert reply["failure"]["error_class"] == "runtime_cwd_unavailable"
    assert not (state / "calls").exists()
    assert _result(spawn("fixture", "valid"))["data"]["pid"] == server.pid


def test_busy_daemon_survives_client_disconnect(state, spawn):
    server = spawn("server")
    _wait_for_server(runtime_daemon.socket_path("test", state))
    caller = spawn("fixture", "abandoned")
    _wait_for_file(state / "calls")
    caller.kill()
    caller.wait(timeout=2)
    assert _result(spawn("fixture", "next"))["data"]["pid"] == server.pid
    assert (state / "calls").read_text().splitlines() == [f"abandoned {server.pid}", f"next {server.pid}"]
    assert (state / "result").read_text() == "next"


def test_lost_reply_never_replays_and_stale_socket_is_recovered(state, spawn):
    path = runtime_daemon.socket_path("test", state)
    server = spawn("server")
    _wait_for_server(path)
    reply = _result(spawn("fixture", "lost", "--user"), code=1)
    assert server.wait(timeout=2) == 17
    assert (state / "calls").read_text().splitlines() == [f"lost {server.pid}"]
    assert reply["failure"]["error_class"] == "runtime_unconfirmed"
    assert reply["failure"]["replay"] is False
    assert reply["failure"]["recovery"]["command"] == "br --session-id=test doctor --user"
    assert path.is_socket()
    # A new invocation starts a real daemon. An unknown command is rejected
    # by the real parser without touching a browser or the fixture command.
    result = _result(spawn("unknown-fixture", "later"), code=2)
    assert result["failure"]["error_class"] == "unknown_command"
    assert (state / "calls").read_text().splitlines() == [f"lost {server.pid}"]
    deadline = time.monotonic() + 4
    while path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not path.exists()


def test_retiring_server_does_not_remove_replacement_socket(state, spawn):
    path = runtime_daemon.socket_path("test", state)
    old = spawn("server")
    _wait_for_server(path)
    path.unlink()
    with socket.socket(socket.AF_UNIX) as replacement:
        replacement.bind(str(path))
        replacement.listen()
        assert old.wait(timeout=4) == 0
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(str(path))


@pytest.mark.parametrize(
    "reply",
    [
        None,
        b"",
        b"not JSON\n",
        b'{"ok":false,"error":"failed"}\n',
        b'{"ok":true}\n',
        b'{"ok":true,"code":false,"stdout":"ok","stderr":""}\n',
        b'{"ok":true,"code":256,"stdout":"ok","stderr":""}\n',
        b'{"ok":true,"code":0,"stdout":"ok","stderr":""}',
    ],
)
def test_invalid_reply_is_one_failure_without_local_retry(reply, monkeypatch, capsys):
    client, peer = socket.socketpair()
    monkeypatch.setattr(runtime_daemon, "_connect_or_start", lambda path: client)
    monkeypatch.setattr(cli, "main", lambda argv: pytest.fail("replayed locally"))
    monkeypatch.delenv("AB_DISABLE_RUNTIME", raising=False)
    monkeypatch.delenv("AB_RUNTIME_DAEMON", raising=False)
    with peer:
        if reply is None:
            sendall = socket.socket.sendall

            def failed_send(sock, data):
                sendall(sock, data)
                raise TimeoutError("request delivered, acknowledgement lost")

            monkeypatch.setattr(socket.socket, "sendall", failed_send)
        else:
            peer.sendall(reply)
        peer.shutdown(socket.SHUT_WR)
        assert _entry.main(["fixture"]) == 1
        assert json.loads(peer.recv(4096)) == {"argv": ["fixture"], "cwd": os.getcwd()}
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1
    failure = json.loads(out)["failure"]
    assert failure["error_class"] == "runtime_unconfirmed"
    assert failure["recovery"]["command"].endswith(" doctor")


def test_output_options_do_not_leak_into_next_parse_error():
    filtered = runtime_daemon._run_cli(["schema", "--jq", ".ok"])
    assert filtered["stdout"] == "true\n"
    rejected = runtime_daemon._run_cli(["unknown-fixture"])
    assert rejected["code"] == 2
    assert json.loads(rejected["stdout"])["failure"]["error_class"] == "unknown_command"


def test_unavailable_lock_never_executes_outside_the_session(state, monkeypatch, capsys):
    path = state / "test.sock"
    path.with_suffix(".lock").mkdir()
    dispatch = runtime_daemon.dispatch
    monkeypatch.delenv("AB_DISABLE_RUNTIME", raising=False)
    monkeypatch.delenv("AB_RUNTIME_DAEMON", raising=False)
    monkeypatch.setattr(runtime_daemon, "dispatch", lambda argv: dispatch(argv, path))
    monkeypatch.setattr(runtime_daemon, "_connect_or_start", lambda _: pytest.fail("sent without a lock"))
    monkeypatch.setattr(cli, "main", lambda _: pytest.fail("ran without a lock"))
    assert _entry.main(["fixture"]) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "runtime_lock_unavailable"


def test_only_startup_failure_can_fall_back(monkeypatch):
    def unavailable(path):
        raise OSError("cannot start")

    calls = []
    monkeypatch.delenv("AB_DISABLE_RUNTIME", raising=False)
    monkeypatch.delenv("AB_RUNTIME_DAEMON", raising=False)
    monkeypatch.setattr(runtime_daemon, "_connect_or_start", unavailable)
    monkeypatch.setattr(cli, "main", lambda argv: calls.append(argv) or 7)
    assert _entry.main(["fixture"]) == 7
    assert calls == [["fixture"]]


def test_overlong_socket_address_runs_locally_without_starting_or_waiting(state, monkeypatch):
    # Darwin's sun_path is 104 bytes including the terminating NUL (Linux 108).
    limit = 104 if sys.platform == "darwin" else 108
    prefix = "目录"
    padding = limit - len(os.fsencode(runtime_daemon.socket_path("test", state / prefix)))
    path = runtime_daemon.socket_path("test", state / (prefix + "x" * padding))
    assert len(os.fsencode(path)) == limit
    assert len(str(path)) < limit
    monkeypatch.setattr(runtime_daemon, "_start", lambda path: pytest.fail("launched an unusable daemon"))
    monkeypatch.setattr(time, "sleep", lambda delay: pytest.fail("waited for an unusable socket"))
    for _ in range(2):
        result = runtime_daemon.dispatch(["unknown-fixture"], path)
        assert result["code"] == 2
        assert json.loads(result["stdout"])["failure"]["error_class"] == "unknown_command"
    assert not path.exists()
