from __future__ import annotations

import argparse
import json

from agent_browser.commands import network as net
from agent_browser.commands.correlate import cmd_correlate
from agent_browser.commands.network import cmd_network
from agent_browser.reverse_context import load_context, update_hooks, update_network


def test_reverse_context_promotes_signed_request(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    ctx = update_network(
        "api.example.test",
        [{"id": 1, "requestId": "r1", "url": "https://api.example.test/x?wts=1&w_rid=abc", "headers": {}}],
        attached=True,
    )
    assert ctx["phase"] == "signature_identified"
    assert ctx["diagnostics"]["blockers"] == ["runtime_hook_missing"]
    loaded = load_context("api.example.test")
    assert loaded["network"]["signed_count"] == 1


def test_event_requests_and_diff_detect_dynamic_signature():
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
    rows = net._event_requests(events)
    assert len(rows) == 2
    assert rows[0]["signed"] is True
    diff = net._diff_maps(net._query_map(rows[0]["url"]), net._query_map(rows[1]["url"]))
    assert set(diff["changed"]) == {"w_rid", "wts"}
    assert "fixed" in diff["same"]


def test_correlate_matches_hook_event(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.commands.correlate.load_context", lambda domain: load_context(domain))
    monkeypatch.setattr(
        "agent_browser.commands.correlate.update_correlations",
        lambda domain, verified, uncorrelated: __import__(
            "agent_browser.reverse_context", fromlist=["update_correlations"]
        ).update_correlations(domain, verified, uncorrelated),
    )
    update_network(
        "api.example.test",
        [
            {
                "id": 1,
                "requestId": "r1",
                "url": "https://api.example.test/x?w_rid=abcdef123456&wts=123456",
                "headers": {},
            }
        ],
        attached=True,
    )
    update_hooks(
        "api.example.test", events=[{"seq": 7, "library": "CryptoJS", "method": "HmacSHA256", "output": "abcdef123456"}]
    )
    args = argparse.Namespace(domain="api.example.test", url="", compact=True)
    rc = cmd_correlate(args)
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["data"]["verified"][0]["matches"][0]["eventSeq"] == 7
    assert out["diagnostics"]["phase"] == "verified"


def test_network_no_delta_does_not_promote_phase(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    ctx = update_network("api.example.test", [], monitoring=True, attached=False, no_delta_reason="no_network_delta")
    assert ctx["phase"] == "discovered"
    assert "network_not_started" in ctx["diagnostics"]["blockers"]


def test_locked_updates_preserve_network_and_hooks(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    update_network("api.example.test", [{"id": 1, "url": "https://api.example.test/x?w_rid=abc"}], attached=True)
    ctx = update_hooks("api.example.test", events=[{"seq": 1, "output": "abcdef123456"}])
    assert ctx["network"]["signed_count"] == 1
    assert ctx["hooks"]["event_count"] == 1


def test_zero_event_hook_does_not_promote_phase(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    update_network(
        "api.example.test",
        [{"id": 1, "url": "https://api.example.test/x?w_rid=abcdef123456&wts=123456"}],
        attached=True,
    )
    ctx = update_hooks("api.example.test", events=[], active=True)
    assert ctx["phase"] == "signature_identified"
    assert ctx["hooks"]["event_count"] == 0
    assert "runtime_hook_missing" in ctx["diagnostics"]["blockers"]


def test_correlate_ignores_param_name_only_false_positive(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.commands.correlate.load_context", lambda domain: load_context(domain))
    monkeypatch.setattr(
        "agent_browser.commands.correlate.update_correlations",
        lambda domain, verified, uncorrelated: __import__(
            "agent_browser.reverse_context", fromlist=["update_correlations"]
        ).update_correlations(domain, verified, uncorrelated),
    )
    update_network(
        "api.example.test",
        [{"id": 1, "requestId": "r1", "url": "https://api.example.test/x?ts=12345678", "headers": {}}],
        attached=True,
    )
    update_hooks(
        "api.example.test",
        events=[
            {
                "seq": 7,
                "library": "builtin",
                "method": "btoa",
                "input": ["contains letters ts only"],
                "output": "no-token-value",
            }
        ],
    )
    rc = cmd_correlate(argparse.Namespace(domain="api.example.test", url="", compact=True))
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is False
    assert out["data"]["verified"] == []
    assert out["diagnostics"]["blockers"] == ["signature_runtime_correlation_missing"]


def test_correlate_ignores_short_token_value_false_positive(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.commands.correlate.load_context", lambda domain: load_context(domain))
    monkeypatch.setattr(
        "agent_browser.commands.correlate.update_correlations",
        lambda domain, verified, uncorrelated: __import__(
            "agent_browser.reverse_context", fromlist=["update_correlations"]
        ).update_correlations(domain, verified, uncorrelated),
    )
    update_network(
        "api.example.test",
        [{"id": 1, "requestId": "r1", "url": "https://api.example.test/x?ts=1", "headers": {}}],
        attached=True,
    )
    update_hooks(
        "api.example.test",
        events=[
            {
                "seq": 7,
                "library": "builtin",
                "method": "btoa",
                "input": ["ordinary unrelated string with digit 1"],
                "output": "not-related",
            }
        ],
    )
    rc = cmd_correlate(argparse.Namespace(domain="api.example.test", url="", compact=True))
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is False
    assert out["data"]["verified"] == []


def test_correlate_token_names_case_insensitive(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.commands.correlate.load_context", lambda domain: load_context(domain))
    monkeypatch.setattr(
        "agent_browser.commands.correlate.update_correlations",
        lambda domain, verified, uncorrelated: __import__(
            "agent_browser.reverse_context", fromlist=["update_correlations"]
        ).update_correlations(domain, verified, uncorrelated),
    )
    update_network(
        "api.example.test",
        [{"id": 1, "requestId": "r1", "url": "https://api.example.test/x?Token=ABCDEF123456", "headers": {}}],
        attached=True,
    )
    update_hooks(
        "api.example.test", events=[{"seq": 7, "library": "CryptoJS", "method": "HmacSHA256", "output": "ABCDEF123456"}]
    )
    rc = cmd_correlate(argparse.Namespace(domain="api.example.test", url="", compact=True))
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is True
    assert out["data"]["verified"][0]["matches"][0]["hitValues"] == ["ABCDEF123456"]


def test_correlate_uses_shared_signature_param_set(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_browser.reverse_context.REVERSE_CONTEXT_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.commands.correlate.load_context", lambda domain: load_context(domain))
    monkeypatch.setattr(
        "agent_browser.commands.correlate.update_correlations",
        lambda domain, verified, uncorrelated: __import__(
            "agent_browser.reverse_context", fromlist=["update_correlations"]
        ).update_correlations(domain, verified, uncorrelated),
    )
    update_network(
        "api.example.test",
        [{"id": 1, "requestId": "r1", "url": "https://api.example.test/x?access_key=ACCESS123456", "headers": {}}],
        attached=True,
    )
    update_hooks(
        "api.example.test", events=[{"seq": 7, "library": "fixture", "method": "sign", "output": "ACCESS123456"}]
    )
    rc = cmd_correlate(argparse.Namespace(domain="api.example.test", url="", compact=True))
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is True
    assert out["data"]["verified"][0]["matches"][0]["hitValues"] == ["ACCESS123456"]


def test_network_list_missing_raw_ok_fails_closed(monkeypatch, capsys):
    monkeypatch.setattr(
        "agent_browser.commands.network.cdp_session.status",
        lambda **kwargs: {
            "ok": True,
            "sessions": [{"targetId": "t1", "url": "https://bilipc.example.test/player.html?cid=35192376176"}],
        },
    )
    monkeypatch.setattr("agent_browser.commands.network.cdp_session.events", lambda **kwargs: {"events": []})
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
