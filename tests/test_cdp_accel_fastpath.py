"""Unit tests for the ab-accel CDP fast-path wiring in cdp.py.

These avoid a live browser by stubbing the accel client; they verify the
daemon path normalizes to the legacy {ok, response:{result}} shape and that
fallback to node happens cleanly when the daemon is unavailable or errors.
"""

from __future__ import annotations

import pytest

from agent_browser import cdp


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    monkeypatch.delenv("AB_DISABLE_ACCEL_CDP", raising=False)
    # point at a present socket path so the existence check passes;
    # individual tests stub the actual client call
    sock = tmp_path / "ab-accel.sock"
    sock.touch()
    monkeypatch.setenv("AB_ACCEL_SOCKET", str(sock))


def _stub_accel(monkeypatch, return_value):
    class _Stub:
        def cdp_command(self, target_id, method, params):
            return return_value

    monkeypatch.setattr("agent_browser.accel_client.get_accel", lambda: _Stub())


def test_accel_success_normalizes_shape(monkeypatch):
    _stub_accel(monkeypatch, {"ok": True, "result": {"result": {"value": 2}}})
    out = cdp._accel_cdp_call("T1", "Runtime.evaluate", {"expression": "1+1"})
    assert out == {"ok": True, "response": {"result": {"result": {"value": 2}}}}


def test_accel_disabled_returns_none(monkeypatch):
    monkeypatch.setenv("AB_DISABLE_ACCEL_CDP", "1")
    assert cdp._accel_cdp_call("T1", "Runtime.evaluate", {}) is None


def test_accel_bypassed_for_input_dispatch(monkeypatch):
    _stub_accel(monkeypatch, {"ok": True, "result": {"should_not": "be used"}})
    assert cdp._accel_cdp_call("T1", "Input.dispatchMouseEvent", {"type": "mouseMoved"}) is None


def test_accel_bypassed_for_bring_to_front(monkeypatch):
    _stub_accel(monkeypatch, {"ok": True, "result": {"should_not": "be used"}})
    assert cdp._accel_cdp_call("T1", "Page.bringToFront", {}) is None


def test_accel_empty_target_returns_none():
    assert cdp._accel_cdp_call("", "Runtime.evaluate", {}) is None


def test_accel_socket_absent_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv("AB_ACCEL_SOCKET", str(tmp_path / "nope.sock"))
    _stub_accel(monkeypatch, {"ok": True, "result": {}})
    assert cdp._accel_cdp_call("T1", "Runtime.evaluate", {}) is None


def test_accel_daemon_error_falls_back(monkeypatch):
    _stub_accel(monkeypatch, {"ok": False, "error": "target not found"})
    # ok=False -> None signals tab_cdp_call to fall back to node
    assert cdp._accel_cdp_call("T1", "Runtime.evaluate", {}) is None


def test_tab_cdp_call_uses_accel_when_available(monkeypatch):
    _stub_accel(monkeypatch, {"ok": True, "result": {"frameId": "F1"}})
    # node path must NOT be called when accel succeeds
    monkeypatch.setattr(cdp, "node_cdp_call", lambda *a, **k: pytest.fail("node path used"))
    out = cdp.tab_cdp_call(19221, "T1", "Page.navigate", {"url": "x"})
    assert out["ok"] and out["response"]["result"] == {"frameId": "F1"}


def test_tab_cdp_call_falls_back_to_node(monkeypatch):
    _stub_accel(monkeypatch, {"ok": False})
    monkeypatch.setattr(cdp, "tabs", lambda port: [{"id": "T1", "webSocketDebuggerUrl": "ws://x"}])
    monkeypatch.setattr(cdp, "node_cdp_call", lambda *a, **k: {"ok": True, "response": {"result": {"via": "node"}}})
    out = cdp.tab_cdp_call(19221, "T1", "Runtime.evaluate", {})
    assert out["response"]["result"]["via"] == "node"
