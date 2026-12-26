"""Routing table for --label: instance CDP vs live-bridge son/union."""

from __future__ import annotations

import argparse

from agent_browser.config import CHROME_PORT, FACADE_PORT
from agent_browser.facade_common import resolve_command_port


def _args(*, label=None, port=None):
    return argparse.Namespace(label=label, port=port)


def test_empty_label_uses_facade_port():
    route = resolve_command_port(_args())
    assert route == {"ok": True, "port": int(FACADE_PORT), "live_label": None}


def test_managed_label_uses_chrome_port(monkeypatch):
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {})
    route = resolve_command_port(_args(label="managed"))
    assert route == {"ok": True, "port": int(CHROME_PORT), "live_label": None}


def test_running_instance_uses_instance_port(monkeypatch):
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {"us": {"port": 19231}})
    monkeypatch.setattr(
        "agent_browser.instances.running_port_for_label", lambda label: 19231 if label == "us" else None
    )
    route = resolve_command_port(_args(label="us"))
    assert route == {"ok": True, "port": 19231, "live_label": None}


def test_registered_but_dead_instance_hard_fails(monkeypatch):
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {"us": {"port": 19231}})
    monkeypatch.setattr("agent_browser.instances.running_port_for_label", lambda label: None)
    route = resolve_command_port(_args(label="us"))
    assert route["ok"] is False
    assert route["error_class"] == "instance_not_running"
    assert route.get("live_label") is None
    assert "instance-up" in str(route.get("recovery") or "")


def test_son_and_union_are_live_labels(monkeypatch):
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {"us": {"port": 19231}})
    for label in ("son", "union"):
        route = resolve_command_port(_args(label=label))
        assert route["ok"] is True
        assert route["live_label"] == label
        assert route.get("error_class") is None


def test_unknown_label_hard_fails(monkeypatch):
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {"jp": {"port": 19232}})
    route = resolve_command_port(_args(label="nope"))
    assert route["ok"] is False
    assert route["error_class"] == "unknown_label"
    assert "jp" in route["available"]
    assert "managed" in route["available"]
    assert "son" not in route["available"]


def test_instance_name_never_falls_to_live(monkeypatch):
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {"us": {"port": 19231}})
    monkeypatch.setattr("agent_browser.instances.running_port_for_label", lambda label: None)
    route = resolve_command_port(_args(label="us"))
    assert route["ok"] is False
    assert route["error_class"] == "instance_not_running"
    assert route.get("live_label") is None


def test_wait_unknown_label_fails(monkeypatch, capsys):
    from agent_browser.facade_common import cmd_wait

    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {})
    args = argparse.Namespace(
        label="nope",
        port=None,
        condition="load",
        value=None,
        timeout=1,
    )
    code = cmd_wait(args)
    out = capsys.readouterr().out
    data = __import__("json").loads(out)
    assert code != 0
    assert data["ok"] is False
    assert data["failure"]["error_class"] == "unknown_label"


def test_unrecognized_label_does_not_contact_user_profiles(monkeypatch):
    from agent_browser import cli, user_chrome

    def unexpected(*args, **kwargs):
        raise AssertionError("unknown label reached the user Chrome adapter")

    monkeypatch.setattr(user_chrome, "profiles", unexpected)
    assert cli.main(["look", "--label", "unknown-user-profile"]) == 1
