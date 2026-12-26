"""Explicit tab selection must not degrade to another page."""

import argparse
import json

import pytest

from agent_browser import cli, facade_go, instances, label_route, state
from agent_browser import target_lifecycle as tl
from agent_browser.commands import page, tabs


def unexpected(*args, **kwargs):
    pytest.fail("unexpected fallback or side effect")


@pytest.mark.parametrize("flags", [["--new-tab"], ["--do", "@e1 click"], ["--wait", "load"]])
def test_live_go_rejects_unsupported_actions_before_navigation(monkeypatch, capsys, flags):
    monkeypatch.setattr(instances, "load_instances", lambda: {})
    monkeypatch.setattr(label_route, "label_navigate", unexpected)
    args = cli.build_parser().parse_args(["go", "https://a.example", "--label", "son", *flags])
    assert facade_go.cmd_go(args) == 2
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "invalid_args"


@pytest.mark.parametrize(
    "argv",
    [
        ["eval", "1", "--active"],
        ["go", "about:blank", "--label", "managed", "--active"],
        ["tabs", "--label", "son", "--active"],
        ["do", "--tab", "", "42", "@e1", "click"],
    ],
)
def test_invalid_selector_stops_before_dispatch(monkeypatch, argv):
    monkeypatch.setattr(state, "migrate_legacy_state", unexpected)
    assert cli.main(argv) == 2


@pytest.mark.parametrize("active", [[], [3], [1, 2], [1]])
def test_active_requires_a_unique_live_match(monkeypatch, active):
    sessions = [{"label": "son", "id": "1"}, {"label": "son", "id": "2"}]
    monkeypatch.setattr(label_route, "_get_sessions", lambda port: {"ok": True, "sessions": sessions})
    monkeypatch.setattr(
        label_route,
        "label_tabs",
        lambda *a, **k: {"ok": True, "result": [{"id": tid, "active": True} for tid in active]},
    )
    monkeypatch.setattr(label_route, "_send_command", unexpected)
    result = label_route.resolve_label_tab("son", follow_active=True)
    if active == [1]:
        assert result["ok"] and result["tab"]["id"] == "1"
    else:
        assert not result["ok"] and result["error"] == "active_tab_unavailable"


@pytest.mark.parametrize("owned", [True, False])
def test_current_never_substitutes_for_a_lost_binding(monkeypatch, owned):
    monkeypatch.setattr(tabs, "read_refs", lambda **k: {"targetId": "A"})
    monkeypatch.setattr(
        tabs, "target_ownership", lambda *a: {"ok": owned, "lease": {"targetId": "A", "leaseId": "L", "port": 1}}
    )
    monkeypatch.setattr(tabs, "current_session_lease", unexpected)
    monkeypatch.setattr(tabs, "touch_lease", lambda *a: None)
    monkeypatch.setattr(tabs.cdp, "tabs", unexpected)
    assert tabs.cmd_target(argparse.Namespace(target_command="current", port=1)) != 0


def test_screenshot_never_switches_from_missing_sticky_target(monkeypatch):
    monkeypatch.setattr(state, "read_refs", lambda **k: {"targetId": "A"})
    monkeypatch.setattr(page, "target_ownership", lambda *a: {"ok": True})
    monkeypatch.setattr(tl, "current_session_lease", unexpected)
    result = page._sticky_or_first([{"type": "page", "id": "B"}], port=1)
    assert not result["ok"] and result["error"] == "stale_sticky_target"


@pytest.mark.parametrize(
    "response", [{"ok": False}, {"ok": True, "result": []}, {"ok": True, "result": [{"id": "other"}]}]
)
def test_stale_live_sessions_are_not_used(monkeypatch, response):
    sessions = [{"label": "son", "id": "1"}]
    monkeypatch.setattr(label_route, "_get_sessions", lambda port: {"ok": True, "sessions": sessions})
    monkeypatch.setattr(label_route, "label_tabs", lambda *a, **k: response)
    monkeypatch.setattr(label_route, "_send_command", unexpected)
    assert not label_route.label_navigate("son", "https://a.example", prefer_tab="1")["ok"]
