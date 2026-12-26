"""Managed go/do must report the last completed phase and stay on one binding."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_browser import facade_do as do
from agent_browser import facade_go as go
from agent_browser import target_lifecycle


def _snapshot(css):
    return {"targetId": "T1", "refs": [{"ref": "@e1", "cssSelector": css}]}


@pytest.fixture
def managed(monkeypatch):
    binding = {"ok": True, "tab": {"id": "T1"}}
    for module in (go, do):
        monkeypatch.setattr(module, "ensure_tab", Mock(return_value=binding))
    monkeypatch.setattr(go, "wait_ready", Mock(return_value={"ok": True}))
    monkeypatch.setattr(go, "_navigation_check", Mock(return_value={"ok": True}))
    monkeypatch.setattr(go, "_snapshot_refs", Mock(return_value=_snapshot("#current")))
    monkeypatch.setattr(go, "write_refs", Mock())
    monkeypatch.setattr(go, "_execute_do_dispatch", Mock(return_value={"ok": True}))
    monkeypatch.setattr(go, "_execute_wait", Mock(return_value=False))
    monkeypatch.setattr(do, "append_event", Mock())
    monkeypatch.setattr(do, "read_refs", Mock(return_value=_snapshot("#current")))
    monkeypatch.setattr(do, "_dispatch_action", Mock(return_value={"ok": True}))
    return SimpleNamespace(url="https://test.invalid/", port=1, tab="T1", do="click @e1",
                           wait_for="selector:#done", ref="@e1", monitor=False)


def test_ready_timeout_never_dispatches(managed, capsys):
    go.wait_ready.return_value = {"ok": False}
    assert go.cmd_go(managed) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["stage"] == "ready"
    go.ensure_tab.assert_called_once_with(1, target_id="T1", url=managed.url, new_tab=False)
    go._execute_do_dispatch.assert_not_called()
    go._execute_wait.assert_not_called()
    assert go.write_refs.call_args.args[0]["refs"] == []


@pytest.mark.parametrize("action", [None, "click @e1"])
@pytest.mark.parametrize("satisfied", [False, True])
def test_wait_outcome_and_final_refs(managed, capsys, action, satisfied):
    managed.do = action
    go._execute_wait.return_value = satisfied
    go._snapshot_refs.side_effect = lambda *_: _snapshot("#after" if go._execute_wait.called else "#before")
    assert go.cmd_go(managed) == int(not satisfied)
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is satisfied and out["data"]["wait"]["satisfied"] is satisfied
    if not satisfied:
        assert out["failure"]["error_class"] == "wait_timeout"
    if action:
        assert out["data"]["do"]["ok"] is True
        go._execute_do_dispatch.assert_called_once()
    assert go.write_refs.call_args.args[0]["refs"] == out["data"]["refs"] == _snapshot("#after")["refs"]


def test_action_failure_skips_wait(managed, capsys):
    go._execute_do_dispatch.return_value = {"ok": False}
    assert go.cmd_go(managed) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["stage"] == "do"
    go._execute_wait.assert_not_called()


def test_single_do_rejects_foreign_refs(managed, capsys):
    do.read_refs.return_value = {**_snapshot("#x"), "targetId": "T2"}
    assert do.cmd_do(managed) == 1
    do.ensure_tab.assert_called_once_with(1, target_id="T1")
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "refs_target_mismatch"
    do._dispatch_action.assert_not_called()


@pytest.mark.parametrize("drift", ["refs_target_mismatch", "refs_changed", "target_lease_changed",
                                    "target_owned_by_other_session", "target_port_mismatch"])
def test_batch_stops_despite_continue_on_error(managed, monkeypatch, capsys, drift):
    managed.batch = json.dumps([{"ref": "@e1", "continueOnError": True}] * 3)
    lease = {"leaseId": "L1"}
    do.ensure_tab.return_value["lease"] = lease
    original = {"ok": True, "lease": lease}
    updated = original
    second = _snapshot("#x")
    if drift == "refs_target_mismatch":
        second["targetId"] = "T2"
    elif drift == "refs_changed":
        second = _snapshot("#different")
    elif drift == "target_lease_changed":
        updated = {"ok": True, "lease": {"leaseId": "L2"}}
    else:
        updated = {"ok": False, "error": drift}
    ownership = Mock(side_effect=[original, updated])
    monkeypatch.setattr(target_lifecycle, "target_ownership", ownership)
    do.read_refs.side_effect = [_snapshot("#x"), second]
    assert do.cmd_do(managed) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["failure"] == {"stage": "binding", "step": 1, "error_class": drift}
    assert len(out["data"]["results"]) == 1
    do._dispatch_action.assert_called_once()
    assert do._dispatch_action.call_args.args[1] == "T1"
    ownership.assert_called_with("T1", port=1)


def test_do_wait_keeps_successful_action_visible(managed, monkeypatch, capsys):
    managed.wait = "#missing"
    monkeypatch.setattr(do, "page_snapshot", Mock(return_value={"snapshot": {}}))
    monkeypatch.setattr("agent_browser.do_actions.wait_for_ref", Mock(return_value=False))
    assert do.cmd_do(managed) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["failure"]["stage"] == "wait"
    assert out["data"]["result"]["ok"] and not out["data"]["wait"]["satisfied"]


@pytest.fixture
def input_socket(monkeypatch):
    import websockets.sync.client

    socket = Mock()
    socket.__enter__ = Mock(return_value=socket)
    socket.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(do.cdp, "tabs", lambda p: [{"id": "T1", "type": "page", "webSocketDebuggerUrl": "ws://local"}])
    monkeypatch.setattr(websockets.sync.client, "connect", Mock(return_value=socket))
    return socket


def _input_replies(rect):
    return [json.dumps({"id": 1, "result": {}}), json.dumps({"id": 2, "result": {"result": {"value": rect}}})]


@pytest.mark.parametrize("event", ["mousePressed", "mouseReleased"])
def test_uncertain_click_is_not_replayed(input_socket, event):
    count = 4 if event == "mousePressed" else 5
    input_socket.recv.side_effect = (_input_replies({"ok": True, "x": 10, "y": 10}) +
                                     [json.dumps({"id": i, "result": {}}) for i in range(3, count)] + [TimeoutError()])
    result = do._execute_do(1, "T1", _snapshot("#btn")["refs"][0], "click", None)
    assert not result["ok"] and result["dispatchAttempted"] and result["event"] == event
    assert input_socket.send.call_count == count
    assert [json.loads(c.args[0])["method"] for c in input_socket.send.call_args_list[:2]] == [
        "Emulation.setFocusEmulationEnabled", "Runtime.evaluate"]


@pytest.mark.parametrize("reason", ["element_disabled", "element_obscured", "element_gone", "element_hidden"])
def test_blocked_click_never_dispatches_or_uses_dom_fallback(input_socket, reason):
    rect = {"ok": False, "error": reason}
    input_socket.recv.side_effect = _input_replies(rect)
    assert do._execute_do(1, "T1", _snapshot("#btn")["refs"][0], "click", None) == rect
    assert input_socket.send.call_count == 2


@pytest.mark.parametrize("action", ["click", "fill"])
@pytest.mark.parametrize("reply", [{"isError": True, "code": "URL_CHANGED"}, {"structuredContent": {"ok": False}}])
def test_web_uncertain_action_is_not_replayed(monkeypatch, capsys, action, reply):
    from agent_browser import web_facade as web

    monkeypatch.setattr(web, "_profile", lambda: {"ok": True, "id": "p"})
    monkeypatch.setattr(web, "_state_load", lambda: {"tabId": 7})
    monkeypatch.setattr(web, "_tab_url", lambda *_: "https://example.invalid")
    monkeypatch.setattr(web, "_elements", lambda *_: [{"tag": "input", "name": "x", "ref": "1"}])
    bridge = Mock(return_value=reply)
    monkeypatch.setattr(web, "_bridge", bridge)
    args = SimpleNamespace(web_command=action, text="x", tag=None, match="x", value="test")
    assert web.cmd_web(args) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == action + "_unconfirmed"
    bridge.assert_called_once()

def test_fill_does_not_reinterpret_value_as_action(monkeypatch):
    refs = _snapshot("#name")["refs"]
    dispatch = Mock(return_value={"ok": True})
    monkeypatch.setattr(do, "_execute_do", dispatch)
    text = "@e2 click  hello"
    assert do._dispatch_action(1, "T1", refs[0], "fill", text, refs)["ok"]
    dispatch.assert_called_once_with(1, "T1", refs[0], "fill", text)
    assert not do._execute_do_dispatch(1, "T1", "typo @e1", refs)["ok"]
    dispatch.assert_called_once()


def test_web_script_skips_automatic_retry(monkeypatch):
    from agent_browser import web_facade as web

    monkeypatch.setattr(web, "_tab_url", lambda *_: "https://example.invalid")
    bridge = Mock(return_value={"isError": True, "code": "URL_CHANGED"})
    monkeypatch.setattr(web, "_bridge", bridge)
    assert web._op("p", 1, "browser_evaluate", {"expression": "x++"})["isError"]
    bridge.assert_called_once()

def test_refs_keep_false_zero_and_empty_values(monkeypatch):
    from agent_browser import simphtml

    item = {"ref": "@e1", "currentValue": "", "checked": False, "offset": 0, "href": None}
    monkeypatch.setattr(simphtml, "_eval_simphtml", Mock(return_value={"ok": True, "snapshot": {"refs": [item]}}))
    assert simphtml.simphtml_snapshot(1, "T")["snapshot"]["refs"] == [
        {"ref": "@e1", "currentValue": "", "checked": False, "offset": 0}]


def test_invalid_batch_shape_fails_before_first_click(managed):
    managed.batch = '[{"ref":"@e1"}, null]'
    assert do.cmd_do(managed) == 1
    do._dispatch_action.assert_not_called()
