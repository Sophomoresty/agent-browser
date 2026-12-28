"""chrome-show and chrome-hide share one handler; the command name picks the direction."""

from __future__ import annotations

import argparse
import json

import pytest

from agent_browser import bridge
from agent_browser.commands import core
from agent_browser.config import CHROME_PORT
from agent_browser.parser import build_parser


def _run(capsys, command, label=None):
    args = argparse.Namespace(command=command, label=label)
    code = core.cmd_chrome_visibility(args)
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def persisted(monkeypatch):
    seen = []
    monkeypatch.setattr(bridge, "_persist_user_visible", lambda visible: seen.append(visible))
    return seen


@pytest.mark.parametrize("command,visible", [("chrome-show", True), ("chrome-hide", False)])
def test_direction_follows_command_and_is_persisted(monkeypatch, capsys, persisted, command, visible):
    calls = []

    def fake_set(port, *, visible):
        calls.append((port, visible))
        return {"ok": True, "visible": visible}

    monkeypatch.setattr(bridge, "set_chrome_visible", fake_set)
    code, out = _run(capsys, command)
    assert code == 0 and out["ok"] is True
    assert calls == [(CHROME_PORT, visible)]
    assert persisted == [visible]


def test_backend_failure_is_not_reported_as_ok(monkeypatch, capsys, persisted):
    monkeypatch.setattr(
        bridge,
        "set_chrome_visible",
        lambda port, *, visible: {"ok": False, "error": "managed Chrome bridge not reachable"},
    )
    code, out = _run(capsys, "chrome-hide")
    assert code != 0 and out["ok"] is False
    assert out["failure"]["error_class"] == "chrome_window_not_found"
    assert persisted == []


def test_unknown_label_fails_without_touching_chrome(monkeypatch, capsys, persisted):
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {})
    monkeypatch.setattr(bridge, "set_chrome_visible", lambda *a, **k: pytest.fail("chrome must not be touched"))
    code, out = _run(capsys, "chrome-show", label="ghost")
    assert code != 0 and out["failure"]["error_class"] == "instance_not_running"
    assert persisted == []


def test_instance_window_uses_its_port_and_leaves_user_visible_alone(monkeypatch, capsys, persisted):
    calls = []
    monkeypatch.setattr("agent_browser.instances.load_instances", lambda: {"us": {"port": 19231}})
    monkeypatch.setattr("agent_browser.instances.cdp.version", lambda p: {"Browser": "test"})
    monkeypatch.setattr("agent_browser.instances._matches_profile", lambda e, p: p == 19231)
    monkeypatch.setattr(
        bridge, "set_chrome_visible", lambda port, *, visible, **kw: calls.append((port, visible)) or {"ok": True}
    )
    code, out = _run(capsys, "chrome-show", label="us")
    assert code == 0 and out["ok"] is True
    assert calls == [(19231, True)]
    assert persisted == []


def test_parser_wires_both_commands_to_the_handler():
    parser = build_parser()
    for command in ("chrome-show", "chrome-hide"):
        args = parser.parse_args([command])
        assert args.command == command
        assert args.func is core.cmd_chrome_visibility
