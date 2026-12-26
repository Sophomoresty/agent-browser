"""Offline page transport tests. Dedicated input focus is covered in test_facade_outcomes."""

from __future__ import annotations

import pytest

from agent_browser import cdp, transport
from agent_browser.config import BRIDGE_PORT

POOL_OK = {"ok": True, "response": {"result": {"via": "pool"}}}
NODE_OK = {"ok": True, "response": {"result": {"via": "node"}}}


def _stub(monkeypatch, *, pool=POOL_OK, node=NODE_OK):
    calls = {"pool": 0, "node": 0}

    def fake_pool(target_id, method, params=None, *, chrome_port=19221, timeout=10.0):
        calls["pool"] += 1
        return pool

    def fake_node(ws_url, method, params=None, timeout=10.0):
        calls["node"] += 1
        return node

    monkeypatch.setattr(transport, "ws_cdp_call", fake_pool)
    monkeypatch.setattr(cdp, "node_cdp_call", fake_node)
    monkeypatch.setattr(cdp, "tab_snapshot", lambda port: [{"id": "T1", "webSocketDebuggerUrl": "ws://x"}])
    return calls


@pytest.mark.parametrize("port_offset", [0, -1])
def test_pool_used_on_bridge_ports(monkeypatch, port_offset):
    calls = _stub(monkeypatch)
    out = cdp.tab_cdp_call(BRIDGE_PORT + port_offset, "T1", "Runtime.evaluate", {})
    assert out["response"]["result"]["via"] == "pool"
    assert calls == {"pool": 1, "node": 0}


@pytest.mark.parametrize("method", ["Runtime.evaluate", "Page.navigate", "DOM.setFileInputFiles"])
def test_pool_error_never_replays_unconfirmed_commands(monkeypatch, method):
    calls = _stub(monkeypatch, pool={"ok": False, "error": "connection closed"})
    out = cdp.tab_cdp_call(BRIDGE_PORT, "T1", method, {})
    assert not out["ok"] and out["outcome"] == "unknown"
    assert calls == {"pool": 1, "node": 0}


def test_named_instance_reuses_its_own_pool(monkeypatch):
    calls = _stub(monkeypatch)
    cdp.tab_cdp_call(BRIDGE_PORT + 5, "T1", "Runtime.evaluate", {})
    assert calls == {"pool": 1, "node": 0}


def test_missing_tab_returns_tab_not_found(monkeypatch):
    calls = _stub(monkeypatch, pool={"ok": False, "error": "gone"})
    monkeypatch.setattr(cdp, "tab_snapshot", lambda port: [])
    out = cdp.tab_cdp_call(BRIDGE_PORT, "T1", "Runtime.evaluate", {})
    assert out == {"ok": False, "error": "tab_not_found", "targetId": "T1", "outcome": "unknown"}
    assert calls["node"] == 0


def test_reuse_is_scoped_and_commands_never_replay(monkeypatch):
    from unittest.mock import Mock

    first, second, replacement = Mock(), Mock(), Mock()
    first.request.side_effect = [{"result": {}}, cdp.ContextError("context_cdp_unconfirmed")]
    second.request.return_value = {"error": {"message": "rejected"}}
    replacement.request.return_value = {"result": {}}
    opened = Mock(side_effect=[first, second, replacement])
    monkeypatch.setattr(transport, "open_page", opened)
    transport.close_pages()
    try:
        assert transport.ws_cdp_call("T", "Page.getFrameTree", chrome_port=1)["ok"]
        assert not transport.ws_cdp_call("T", "Runtime.evaluate", chrome_port=2)["ok"]
        assert not transport.ws_cdp_call("T", "Runtime.evaluate", chrome_port=1)["ok"]
        assert opened.call_count == 2 and first.request.call_count == 2 and first.close.called
        assert transport.ws_cdp_call("T", "Page.getFrameTree", chrome_port=1)["ok"]
        assert opened.call_count == 3
    finally:
        transport.close_pages()
    assert second.close.called and replacement.close.called
