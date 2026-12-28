from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import struct
import subprocess
from contextlib import ExitStack, nullcontext, suppress
from types import SimpleNamespace

import pytest

from agent_browser.bridge_chrome import NODE_SHIM
from agent_browser.commands.bridge_cmds import cmd_bridge_health


def test_old_pid_file_cannot_signal_a_different_process(tmp_path, monkeypatch):
    import signal

    from agent_browser import bridge_chrome as launch

    script = tmp_path / "state folder" / "cdp-http-shim.cjs"
    marker = tmp_path / "shim.pid"
    marker.write_text("4242")
    monkeypatch.setattr(launch, "CDP_HTTP_PID_FILE", marker)
    monkeypatch.setattr(launch, "CDP_HTTP_SCRIPT", script)
    stamp = "Sun Dec 27 10:00:00 2026 "
    current = stamp + "node /other/path/cdp-http-shim.cjs"
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=current))
    signals = []

    def signal_process(pid, sig):
        nonlocal current
        signals.append((pid, sig))
        current = f"Sun Dec 27 10:00:05 2026 node {script}"

    monkeypatch.setattr(launch.os, "kill", signal_process)
    assert not launch.stop_shim(19222)["stopped"]
    assert not signals
    current = stamp + f"node {script}"
    assert launch.stop_shim(19222)["stopped"]
    assert signals == [(4242, signal.SIGTERM)]


@pytest.mark.skipif(not shutil.which("node"), reason="the managed HTTP bridge requires Node.js")
def test_discarding_state_also_stops_its_forwarder(tmp_path):
    folder = tmp_path / "temporary state"
    folder.mkdir()
    script = folder / "cdp-http-shim.cjs"
    script.write_text(NODE_SHIM + "\nserver.on('listening', () => console.log(server.address().port));")
    with subprocess.Popen(
        ["node", str(script)], env=dict(os.environ, CDP_HTTP_PORT="0"), stdout=subprocess.PIPE
    ) as proc:
        try:
            assert proc.stdout and int(proc.stdout.readline()) > 0
            shutil.rmtree(folder)
            assert proc.wait(timeout=6) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()


@pytest.mark.skipif(not shutil.which("node"), reason="the managed HTTP bridge requires Node.js")
def test_disconnect_only_closes_one_upgraded_connection():
    # Two sessions share the HTTP bridge. A client may exit while its
    # browser-side connection is still open, for example on context release.
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(4)
        env = dict(os.environ, CDP_HTTP_PORT="0", CDP_TARGET_PORT=str(listener.getsockname()[1]))
        script = NODE_SHIM + "\nserver.on('listening', () => console.log(server.address().port));"
        proc = stack.enter_context(subprocess.Popen(["node", "-e", script], env=env, stdout=subprocess.PIPE))
        stack.callback(proc.terminate)
        assert proc.stdout
        address = ("127.0.0.1", int(proc.stdout.readline()))

        def connect():
            client = stack.enter_context(socket.create_connection(address, timeout=4))
            client.sendall(
                b"GET /test HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n"
            )
            peer = stack.enter_context(listener.accept()[0])
            peer.settimeout(4)
            with peer.makefile("rb") as request:
                assert request.readline() == b"GET /test HTTP/1.1\r\n"
                while request.readline() not in (b"\r\n", b""):
                    pass
            return client, peer

        first, left = connect()
        second, right = connect()
        first.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        first.close()
        with suppress(ConnectionResetError):
            assert left.recv(1) == b""
        right.sendall(b"x")
        assert second.recv(1) == b"x"
        assert proc.poll() is None


@pytest.mark.parametrize(
    "available,same_browser,failure",
    [
        (False, False, "bridge_not_ready"),
        (True, False, "browser_endpoint_mismatch"),
        (True, True, ""),
    ],
)
def test_bridge_health_requires_correct_endpoint_and_redacts_details(
    monkeypatch, capsys, available, same_browser, failure
):
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.cdp.version",
        lambda port: (
            {
                "Browser": "Chrome/test",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/browser/{'correct' if same_browser or port == 19221 else 'other'}",
            }
            if available and port in {19222, 19221}
            else None
        ),
    )
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.cdp.tabs", lambda port: [{"type": "page", "url": "private-content"}]
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.live.live_status", lambda port: {"ok": False})
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.live.live_link_status", lambda port: {"ok": False})
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.bridge_extension.extension_status", lambda port: {"ok": True}
    )
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.bridge._windows_extension_dir",
        lambda: pytest.fail("health must not sync the extension"),
    )
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.bridge.chrome_launch_diagnostics",
        lambda port: {"ok": True, "agentReady": True, "commandLine": "private-content"},
    )
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.browser_context.browser",
        lambda port: nullcontext(
            SimpleNamespace(targets=lambda: {"id": {"url": "chrome-extension://private-content"}})
        ),
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.state_db.observed_tabs", lambda port, tabs: 0)
    rc = cmd_bridge_health(argparse.Namespace(port=19222, live_port=19225))
    out = json.loads(capsys.readouterr().out)
    assert rc == int(bool(failure))
    assert out["ok"] is (not failure)
    if failure:
        assert out["failure"]["error_class"] == failure
    assert out["data"]["transport"] == "direct-cdp" and "cdpSession" not in out["data"]
    assert not out["data"]["live"]["ok"]
    assert out["data"]["proxy_matches_target"] is same_browser
    assert out["data"]["extension_target_count"] == int(available) and out["data"]["tab_count"] == 1
    assert "private-content" not in json.dumps(out)
    assert "webSocketDebuggerUrl" not in json.dumps(out)


@pytest.mark.parametrize(
    "args",
    [
        ["schema"],
        ["doctor"],
        ["self-test"],
        ["bridge-health"],
        ["bridge-health", "--live-port", "1"],
        ["proxy", "get"],
        ["instance-list"],
        ["--user", "doctor"],
        ["--user", "tabs"],
    ],
)
def test_status_on_empty_install_never_bootstraps_state(args, tmp_path):
    import sys

    empty = tmp_path / "not-created"
    # A custom, empty user Chrome home must never import another installation.
    other = tmp_path / ".agent-browser" / "runtime"
    other.mkdir(parents=True)
    (other / "client.py").write_text("raise AssertionError('wrong runtime')\n")
    env = dict(
        os.environ,
        HOME=str(tmp_path),
        AGENT_BROWSER_STATE_DIR=str(empty / "br"),
        AB_SESSION_ID="observing",
        AGENT_BROWSER_CHROME_PORT="1",
        AGENT_BROWSER_BRIDGE_PORT="1",
        AGENT_BROWSER_USER_CHROME_HOME=str(empty / "agent-browser"),
        AB_PROXY_STATE=str(empty / "proxy.json"),
        npm_config_offline="true",
    )
    env.pop("AGENT_BROWSER_USER_CHROME_RUNTIME", None)
    p = subprocess.run(
        [sys.executable, "-B", "-m", "agent_browser", *args], text=True, env=env, capture_output=True, timeout=8
    )
    assert p.returncode in (0, 1) and len(p.stdout.splitlines()) == 1
    out = json.loads(p.stdout)
    assert out["ok"] is (p.returncode == 0)
    assert not empty.exists()
    if args[0] in {"schema", "self-test", "instance-list", "proxy"}:
        assert out["ok"], out.get("summary")
    if args == ["bridge-health"]:
        assert "live" not in out["data"] and "live_link" not in out["data"]
    if "--user" in args:
        assert not out["ok"] and out["failure"]["error_class"] == "bridge_missing"
        assert out["failure"]["recovery"]["command"] == "agent-browser setup"
