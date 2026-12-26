"""Regression coverage for focused observations, binding and recovery."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_browser import ax_tree, cli, monitor, simphtml, state
from agent_browser import facade_do as do
from agent_browser import facade_go as go
from agent_browser import facade_look as look
from agent_browser.commands import screenshot
from agent_browser.parser import build_parser


def snapshot():
    return {
        "url": "https://example.invalid/",
        "title": "Items",
        "counts": {"refs": 2},
        "documentId": "D",
        "snapshotId": "D/2",
        "refs": [{"ref": "@e5", "text": "first"}, {"ref": "@e8"}],
    }


def observed():
    return look.snapshot_state("tab", snapshot(), 20, "#box")


@pytest.mark.parametrize("key", ["targetId", "documentId", "url", "selector", "limit"])
def test_delta_never_reveals_foreign_rows(key):
    old = {**observed(), key: "other", "refs": [{"ref": "@e61", "text": "other"}]}
    assert look._delta(old, observed()) == {"mode": "full", "reset": key}


def test_delta_preserves_full_action_set(monkeypatch, capsys):
    old = observed()
    old["refs"] = [{"ref": "@e5", "text": "first"}, {"ref": "@e6"}, {"ref": "@e8", "text": "before"}]
    monkeypatch.setattr(look, "read_refs", lambda **kw: old)
    monkeypatch.setattr(look, "write_refs", saved := Mock())
    monkeypatch.setattr(simphtml, "simphtml_snapshot", Mock(return_value={"ok": True, "snapshot": snapshot()}))
    args = SimpleNamespace(diff=True, selector="#box", limit=20)
    assert look._look_simphtml(args, 1, {"id": "tab"}) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["mode"] == "diff" and data["refs"] == [{"ref": "@e8"}] and data["removed"] == ["@e6"]
    assert data["counts"] == {"refs": 2, "returned": 1}
    assert saved.call_args.args[0]["refs"] == snapshot()["refs"]
    assert "documentId" not in data and "snapshotId" not in data


@pytest.mark.parametrize("bad", ["1", "e1", "@e1", "@e01", "@a5", "@@e5", "", "@e0"])
def test_refs_are_not_array_offsets(bad):
    assert do._ref(observed(), bad) is None
    assert do._ref(observed(), "@e5") == {"ref": "@e5", "token": "D/2"}
    assert do._ref({**observed(), "snapshotId": ""}, "@e5") is None


@pytest.mark.parametrize(
    "args",
    [
        ["look", "-s", " "],
        ["look", "-s", "#x", "--a11y"],
        ["look", "--diff", "--text"],
        ["look", "--all"],
        ["look", "-d", "-1", "--a11y"],
        ["look", "--depth", "3"],
        ["look", "--label", "son", "--diff"],
        ["look", "--text", "--limit", "0"],
        ["session", "--label", "A", "close-context", "fake", "--label", "B"],
        ["task", "--tab", "A", "download", "/test", "--output", "/fake", "--tab", "B"],
        ["do", "--batch", "[]", "@e1"],
        ["do", "#field", "get", "--frame", "iframe", "--wait", "#done"],
    ],
)
def test_bad_request_never_calls_chrome(monkeypatch, capsys, args):
    monkeypatch.setattr(state, "migrate_legacy_state", Mock(side_effect=AssertionError("unexpected page access")))
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "invalid_args"


@pytest.mark.parametrize(
    "args",
    [
        ["look", "--simplified", "--a11y"],
        ["go", "about:blank", "--reuse"],
        ["do", "@e5", "--monitor", "--no-monitor"],
        ["screenshot", "--annotate", "--no-annotate"],
        ["look", "--label", "a", "--label", "b"],
        ["look", "--tab", "A", "--tab", "B"],
    ],
)
def test_ambiguous_or_inert_flags_are_rejected(args, capsys):
    with pytest.raises(SystemExit) as failure:
        build_parser().parse_args(args)
    assert failure.value.code == 2
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "invalid_args"


def test_query_exact_schema_without_migration(monkeypatch, capsys):
    monkeypatch.setattr(state, "migrate_legacy_state", Mock(side_effect=AssertionError("unexpected migration")))
    assert cli.main(["schema", "do"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["actions"] == list(do.KNOWN_ACTIONS)
    assert cli.main(["schema", "session", "close-context"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert {p["name"] for p in data["parameters"]} == {"context_id", "--port", "--label"}
    assert cli.main(["schema", "task", "download"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["exclusive"] == [
        {"options": ["--out-dir", "-o"], "required": True}
    ]
    assert cli.main(["schema", "version"]) == 0
    assert "parameters" not in json.loads(capsys.readouterr().out)["data"]
    assert cli.main(["schema", "unknown"]) == 2


def test_ax_uses_protocol_depth_and_no_dom_markers(monkeypatch):
    nodes = [{"role": {"value": "button"}, "name": {"value": str(i)}} for i in range(5)]
    source = Mock(return_value={"ok": True, "response": {"result": {"nodes": nodes}}})
    monkeypatch.setattr(ax_tree, "ws_cdp_call", source)
    result = ax_tree.get_ax_snapshot("T", max_depth=4, limit=2)
    source.assert_called_once_with("T", "Accessibility.getFullAXTree", {"depth": 4}, chrome_port=19221, timeout=15.0)
    assert result["truncated"] and [r["ref"] for r in result["refs"]] == ["@a1", "@a2"]


def test_snapshot_failure_stops_go_before_action(monkeypatch, capsys):
    monkeypatch.setattr(go, "ensure_tab", Mock(return_value={"ok": True, "tab": {"id": "T"}}))
    monkeypatch.setattr(go, "wait_ready", Mock(return_value={"ok": True}))
    monkeypatch.setattr(go, "_navigation_check", Mock(return_value={"ok": True}))
    monkeypatch.setattr(go, "_execute_do_dispatch", Mock(side_effect=AssertionError("unsafe replay")))
    monkeypatch.setattr(go, "write_refs", write := Mock())
    monkeypatch.setattr(simphtml, "_eval_simphtml", called := Mock(return_value={"ok": False, "error": "gone"}))
    assert go.cmd_go(SimpleNamespace(url="https://example.invalid", port=1, do="@e1 click")) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["stage"] == "snapshot"
    called.assert_called_once()
    assert not write.call_args.args[0]["refs"]


@pytest.fixture
def actions(monkeypatch):
    monkeypatch.setattr(do, "ensure_tab", Mock(return_value={"ok": True, "tab": {"id": "tab"}}))
    monkeypatch.setattr(do, "read_refs", Mock(return_value=observed()))
    monkeypatch.setattr(do, "append_event", Mock())
    monkeypatch.setattr(do, "_dispatch_action", dispatch := Mock(return_value={"ok": True}))
    return dispatch


@pytest.mark.parametrize(
    "invalid",
    [
        {"ref": "@e2"},
        {"ref": "@e8", "action": "fill"},
        {"ref": "@e8", "action": "typo"},
        {"ref": "#x", "action": "select", "value": "x", "frame": "#frame"},
        {"ref": "@e8", "action": "fill", "value": {}},
        {"ref": "@e8", "acton": "fill"},
        {"ref": "@e8", "continueOnError": "false"},
    ],
)
def test_batch_is_validated_before_first_write(actions, capsys, invalid):
    batch = json.dumps([{"ref": "@e5", "action": "click"}, invalid])
    assert do.cmd_do(SimpleNamespace(port=1, batch=batch)) == 1
    reply = json.loads(capsys.readouterr().out)
    assert reply["failure"]["step"] == 1 and reply["data"]["results"] == []
    actions.assert_not_called()


def test_batch_stops_on_stale_even_with_continue(actions, capsys):
    actions.return_value = {"ok": False, "error": "stale_ref"}
    batch = json.dumps([{"ref": "@e5", "continueOnError": True}, {"ref": "@e8"}])
    assert do.cmd_do(SimpleNamespace(port=1, batch=batch)) == 1
    reply = json.loads(capsys.readouterr().out)
    assert reply["failure"]["recovery"]["command"] == "br look --tab tab --port 1"
    actions.assert_called_once()


def test_monitor_disabled_does_no_observation(actions, monkeypatch, capsys):
    forbidden = Mock(side_effect=AssertionError("unexpected snapshot"))
    monkeypatch.setattr(monitor, "start_monitor", forbidden)
    monkeypatch.setattr(monitor, "diff_monitor", forbidden)
    monkeypatch.setattr(do.cdp, "eval_tab", forbidden)
    assert do.cmd_do(SimpleNamespace(port=1, ref="@e5", monitor=False)) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert {"changes", "monitorChanges", "monitorUnavailable"}.isdisjoint(data)
    actions.assert_called_once()


def test_screenshot_ignores_other_pages(monkeypatch):
    monkeypatch.setattr(screenshot, "read_refs", Mock(return_value=observed()))
    monkeypatch.setattr(screenshot.cdp, "eval_tab", Mock(side_effect=AssertionError("wrong target")))
    assert screenshot._get_ref_positions(1, "another-tab", False) == []
