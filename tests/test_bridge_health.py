from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from agent_browser.commands.bridge_cmds import cmd_bridge_health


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
    import os
    import subprocess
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
