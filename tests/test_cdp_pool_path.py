"""Unit tests for the websockets pool path in cdp.tab_cdp_call.

The pool and the node fallback are stubbed, so no live browser is needed.
"""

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
    monkeypatch.setattr(cdp, "tabs", lambda port: [{"id": "T1", "webSocketDebuggerUrl": "ws://x"}])
    return calls


@pytest.mark.parametrize("port_offset", [0, -1])
def test_pool_used_on_bridge_ports(monkeypatch, port_offset):
    calls = _stub(monkeypatch)
    out = cdp.tab_cdp_call(BRIDGE_PORT + port_offset, "T1", "Runtime.evaluate", {})
    assert out["response"]["result"]["via"] == "pool"
    assert calls == {"pool": 1, "node": 0}


@pytest.mark.parametrize("method", ["Input.dispatchMouseEvent", "Input.insertText", "Page.bringToFront"])
def test_focus_sensitive_methods_bypass_pool(monkeypatch, method):
    calls = _stub(monkeypatch)
    out = cdp.tab_cdp_call(BRIDGE_PORT, "T1", method, {})
    assert out["response"]["result"]["via"] == "node"
    assert calls == {"pool": 0, "node": 1}


def test_pool_error_falls_back_to_node(monkeypatch):
    calls = _stub(monkeypatch, pool={"ok": False, "error": "connection closed"})
    out = cdp.tab_cdp_call(BRIDGE_PORT, "T1", "Runtime.evaluate", {})
    assert out["response"]["result"]["via"] == "node"
    assert calls == {"pool": 1, "node": 1}


def test_other_ports_skip_pool(monkeypatch):
    calls = _stub(monkeypatch)
    cdp.tab_cdp_call(BRIDGE_PORT + 5, "T1", "Runtime.evaluate", {})
    assert calls == {"pool": 0, "node": 1}


def test_missing_tab_returns_tab_not_found(monkeypatch):
    calls = _stub(monkeypatch, pool={"ok": False, "error": "gone"})
    monkeypatch.setattr(cdp, "tabs", lambda port: [])
    out = cdp.tab_cdp_call(BRIDGE_PORT, "T1", "Runtime.evaluate", {})
    assert out == {"ok": False, "error": "tab_not_found", "targetId": "T1"}
    assert calls["node"] == 0
