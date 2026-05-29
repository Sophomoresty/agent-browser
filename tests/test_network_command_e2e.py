from __future__ import annotations

import argparse
import json

from agent_browser.commands.network import cmd_network


def test_network_command_list_diff_inspect_writes_context(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    monkeypatch.setattr(
        "agent_browser.commands.network.update_network",
        lambda domain, requests, monitoring=True, target_id="", attached=False, no_delta_reason="": __import__(
            "agent_browser.reverse_context", fromlist=["update_network"]
        ).update_network(
            domain,
            requests,
            monitoring=monitoring,
            target_id=target_id,
            attached=attached,
            no_delta_reason=no_delta_reason,
        ),
    )
    events = [
        {
            "seq": 1,
            "targetId": "t1",
            "method": "Network.requestWillBeSent",
            "params": {
                "requestId": "a",
                "request": {
                    "url": "https://api.example.test/x?wts=1&w_rid=abc&fixed=1",
                    "method": "GET",
                    "headers": {"X-A": "1"},
                },
            },
        },
        {
            "seq": 2,
            "targetId": "t1",
            "method": "Network.responseReceived",
            "params": {
                "requestId": "a",
                "response": {
                    "url": "https://api.example.test/x?wts=1&w_rid=abc&fixed=1",
                    "status": 200,
                    "headers": {"ct": "json"},
                },
            },
        },
        {
            "seq": 3,
            "targetId": "t1",
            "method": "Network.requestWillBeSent",
            "params": {
                "requestId": "b",
                "request": {
                    "url": "https://api.example.test/x?wts=2&w_rid=def&fixed=1",
                    "method": "GET",
                    "headers": {"X-A": "1"},
                },
            },
        },
    ]
    monkeypatch.setattr("agent_browser.commands.network.cdp_session.ensure_session", lambda **kwargs: {"ok": True})
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.events",
        lambda **kwargs: {"ok": True, "count": len(events), "events": events, "lastSeq": 3},
    )
    calls = []

    def fake_command(*args, **kwargs):
        calls.append(args)
        return {"ok": True, "result": {"value": 2}}

    monkeypatch.setattr("agent_browser.commands.network.cdp_session.command", fake_command)
    base = dict(
        network_command="list",
        target_id="t1",
        filter="",
        since=0,
        limit=50,
        signed_only=False,
        session_port=19223,
        compact=True,
    )
    assert cmd_network(argparse.Namespace(**base)) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["data"]["count"] == 2
    assert listed["diagnostics"]["blockers"] == ["runtime_hook_missing"]
    diff_args = argparse.Namespace(**{**base, "network_command": "diff", "left": "1", "right": "3"})
    assert cmd_network(diff_args) == 0
    diffed = json.loads(capsys.readouterr().out)
    assert set(diffed["data"]["query"]["changed"]) == {"w_rid", "wts"}
    inspect_args = argparse.Namespace(
        **{**base, "network_command": "inspect", "request_id": "a", "include_body": False}
    )
    assert cmd_network(inspect_args) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["data"]["request"]["status"] == 200
    command_args = argparse.Namespace(
        network_command="command",
        target_id="t1",
        method="Runtime.evaluate",
        params_json='{"expression":"1+1"}',
        session_port=19223,
        compact=True,
    )
    assert cmd_network(command_args) == 0
    commanded = json.loads(capsys.readouterr().out)
    assert commanded["data"]["ok"] is True
    body_args = argparse.Namespace(**{**base, "network_command": "inspect", "request_id": "a", "include_body": True})
    assert cmd_network(body_args) == 0
    with_body = json.loads(capsys.readouterr().out)
    assert with_body["data"]["body"]["ok"] is True
    assert calls[-1][0] == "t1"


def test_network_list_empty_does_not_promote_context(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    monkeypatch.setattr(
        "agent_browser.commands.network.update_network",
        lambda domain, requests, monitoring=True, target_id="", attached=False, no_delta_reason="": __import__(
            "agent_browser.reverse_context", fromlist=["update_network"]
        ).update_network(
            domain,
            requests,
            monitoring=monitoring,
            target_id=target_id,
            attached=attached,
            no_delta_reason=no_delta_reason,
        ),
    )
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.status",
        lambda **kwargs: {
            "ok": True,
            "sessions": [{"targetId": "t1", "url": "https://bilipc.example.test/player.html?cid=35192376176"}],
        },
    )
    monkeypatch.setattr("agent_browser.commands.network.cdp_session.ensure_session", lambda **kwargs: {"ok": True})
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.events",
        lambda **kwargs: {"ok": True, "count": 0, "events": [], "lastSeq": 0},
    )
    args = argparse.Namespace(
        network_command="list",
        target_id="t1",
        filter="35192376176",
        since=0,
        limit=50,
        signed_only=False,
        session_port=19223,
        compact=True,
    )
    assert cmd_network(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["context"]["phase"] == "discovered"
    assert out["data"]["context"]["domain"] == "bilipc.example.test"
    assert "network_not_started" in out["diagnostics"]["blockers"]


def test_network_list_does_not_retarget_running_session(monkeypatch):
    ensure_calls = []
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.status",
        lambda **kwargs: {
            "ok": True,
            "targetPort": 9229,
            "sessions": [{"targetId": "t1", "url": "https://bilipc.example.test/player.html?cid=35192376176"}],
        },
    )
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.ensure_session",
        lambda **kwargs: ensure_calls.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.events",
        lambda **kwargs: {"ok": True, "count": 0, "events": [], "lastSeq": 0},
    )
    args = argparse.Namespace(
        network_command="list",
        target_id="t1",
        filter="35192376176",
        since=0,
        limit=50,
        signed_only=False,
        session_port=19223,
        compact=True,
    )
    cmd_network(args)
    assert ensure_calls == []


def test_network_start_passes_target_port_to_sidecar(monkeypatch, capsys):
    attach_calls = []
    monkeypatch.setattr(
        "agent_browser.commands.network._resolve_target",
        lambda port, target_id: {
            "id": "t1",
            "type": "page",
            "url": "https://bilipc.example.test/player.html?cid=35192376176",
            "title": "fixture",
        },
    )
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.attach",
        lambda target_id, **kwargs: (
            attach_calls.append((target_id, kwargs))
            or {"ok": True, "targetId": target_id, "url": "https://bilipc.example.test/player.html?cid=35192376176"}
        ),
    )
    args = argparse.Namespace(
        network_command="start", target_id="t1", filter="35192376176", port=9229, session_port=19223, compact=True
    )
    assert cmd_network(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert attach_calls == [
        ("t1", {"domains": ["Network"], "filter_text": "35192376176", "port": 19223, "target_port": 9229})
    ]


def test_network_list_sidecar_failure_returns_failure_envelope(monkeypatch, capsys):
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.status",
        lambda **kwargs: {
            "ok": True,
            "sessions": [{"targetId": "t1", "url": "https://bilipc.example.test/player.html?cid=35192376176"}],
        },
    )
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.events",
        lambda **kwargs: {"ok": False, "error": "sidecar_down", "events": []},
    )
    args = argparse.Namespace(
        network_command="list",
        target_id="t1",
        filter="35192376176",
        since=0,
        limit=50,
        signed_only=False,
        session_port=19223,
        compact=True,
    )
    assert cmd_network(args) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["failure"]["error_class"] == "network_command_failed"
    assert "sidecar_down" in out["failure"]["symptoms"][0]
