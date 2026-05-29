from __future__ import annotations

import argparse
import json

from agent_browser.commands.bridge_cmds import cmd_bridge_health


def test_bridge_health_rejects_cdp_session_target_port_mismatch(monkeypatch, capsys):
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.cdp.version",
        lambda port: (
            {"Browser": "Chrome/test", "webSocketDebuggerUrl": "ws://browser"} if port in {19222, 19221} else None
        ),
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.cdp.tabs", lambda port: [])
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.live.live_status", lambda port: {"ok": True})
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.live.live_link_status", lambda port: {"ok": True})
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.cdp_session.status", lambda: {"ok": True, "targetPort": 9229}
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.bridge._windows_extension_dir", lambda: {"ok": True})
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.bridge.chrome_launch_diagnostics",
        lambda port: {"ok": True, "agentReady": True},
    )
    monkeypatch.setattr(
        "agent_browser.commands.bridge_cmds.cdp.node_cdp_call",
        lambda *a, **kw: {"ok": True, "response": {"result": {"targetInfos": []}}},
    )
    monkeypatch.setattr("agent_browser.commands.bridge_cmds.owned_view", lambda port: {"owned": []})
    rc = cmd_bridge_health(argparse.Namespace(port=19222, live_port=19225, compact=True))
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["ok"] is False
    assert out["failure"]["error_class"] == "cdp_session_target_port_mismatch"
    assert out["data"]["cdpSessionTargetPortOk"] is False
