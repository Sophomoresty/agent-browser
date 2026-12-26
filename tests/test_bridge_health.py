from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from agent_browser.commands.bridge_cmds import cmd_bridge_health


@pytest.mark.parametrize("session_port,same_browser,failure", [
    (9229, True, "cdp_session_target_port_mismatch"),
    (19222, False, "browser_endpoint_mismatch"),
    (19222, True, ""),
])
def test_bridge_health_requires_correct_endpoint_and_redacts_details(
    monkeypatch, capsys, session_port, same_browser, failure
):
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.cdp.version",
        lambda port: (
            {"Browser": "Chrome/test", "webSocketDebuggerUrl":
             f"ws://127.0.0.1:{port}/devtools/browser/{'correct' if same_browser or port == 19221 else 'other'}"} if port in {19222, 19221} else None
        ),
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.cdp.tabs", lambda port: [{"type": "page", "url": "private-content"}])
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.live.live_status", lambda port: {"ok": True})
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.live.live_link_status", lambda port: {"ok": True})
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.cdp_session.status", lambda: {"ok": True, "targetPort": session_port, "sessions": ["private-content"]}
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.bridge._windows_extension_dir", lambda: {"ok": True})
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.bridge.chrome_launch_diagnostics",
        lambda port: {"ok": True, "agentReady": True, "commandLine": "private-content"},
    )
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.browser_context.browser",
        lambda port: nullcontext(SimpleNamespace(targets=lambda: {"id": {"url": "chrome-extension://private-content"}})),
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.owned_view", lambda port, tabs: {"owned": []})
    rc = cmd_bridge_health(argparse.Namespace(port=19222, live_port=19225))
    out = json.loads(capsys.readouterr().out)
    assert rc == int(bool(failure))
    assert out["ok"] is (not failure)
    if failure:
        assert out["failure"]["error_class"] == failure
    assert out["data"]["cdpSessionTargetPortOk"] is (session_port == 19222)
    assert out["data"]["proxy_matches_target"] is same_browser
    assert out["data"]["extension_target_count"] == out["data"]["tab_count"] == 1
    assert "private-content" not in json.dumps(out)
    assert "webSocketDebuggerUrl" not in json.dumps(out)
