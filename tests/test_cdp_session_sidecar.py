from __future__ import annotations

from agent_browser import cdp_session


def test_cdp_session_sidecar_status(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_browser.cdp_session.STATE_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.cdp_session.CDP_SESSION_SCRIPT", tmp_path / "cdp-session.cjs")
    monkeypatch.setattr("agent_browser.cdp_session.CDP_SESSION_PID_FILE", tmp_path / "cdp-session.pid")
    monkeypatch.setattr("agent_browser.reverse_context.update_browser_session", lambda **kwargs: {"ok": kwargs.get("ok")})
    port = 19370
    try:
        result = cdp_session.ensure_session(port=port, target_port=19371, force_restart=True)
        assert result["ok"] is True
        status = cdp_session.status(port)
        assert status["ok"] is True
        assert status["sessionCount"] == 0
    finally:
        cdp_session.stop_session(pid_file=tmp_path / "cdp-session.pid")


def test_cdp_session_restarts_on_target_port_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_browser.cdp_session.STATE_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.cdp_session.CDP_SESSION_SCRIPT", tmp_path / "cdp-session.cjs")
    monkeypatch.setattr("agent_browser.cdp_session.CDP_SESSION_PID_FILE", tmp_path / "cdp-session.pid")
    monkeypatch.setattr("agent_browser.reverse_context.update_browser_session", lambda **kwargs: {"ok": kwargs.get("ok")})
    first_port = 19372
    try:
        first = cdp_session.ensure_session(port=first_port, target_port=19373, force_restart=True)
        assert first["ok"] is True
        second = cdp_session.ensure_session(port=first_port, target_port=19374)
        assert second["ok"] is True
        assert second["targetPort"] == 19374
        assert second.get("pid") != first.get("pid")
    finally:
        cdp_session.stop_session(pid_file=tmp_path / "cdp-session.pid")


def test_cdp_session_refuses_stale_port_that_ignores_sigterm(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_browser.cdp_session.STATE_DIR", tmp_path)
    monkeypatch.setattr("agent_browser.cdp_session.CDP_SESSION_SCRIPT", tmp_path / "cdp-session.cjs")
    monkeypatch.setattr("agent_browser.cdp_session.CDP_SESSION_PID_FILE", tmp_path / "cdp-session.pid")
    monkeypatch.setattr("agent_browser.reverse_context.update_browser_session", lambda **kwargs: {"ok": kwargs.get("ok")})
    port = 19376
    monkeypatch.setattr(
        "agent_browser.cdp_session.status", lambda port=port: {"ok": True, "targetPort": 11111, "pid": 99, "port": port}
    )
    monkeypatch.setattr("agent_browser.cdp_session._wait_status_down", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        "agent_browser.cdp_session.subprocess.Popen",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Popen should not be called when stale port remains bound")
        ),
    )
    try:
        result = cdp_session.ensure_session(port=port, target_port=22222, force_restart=True)
        assert result["ok"] is False
        assert result["error"] == "cdp_session_port_still_bound"
        assert result["targetPort"] == 11111
    finally:
        pass


def test_cdp_session_node_filter_retains_matched_request_chain():
    from agent_browser.cdp_session_node import CDP_SESSION_NODE

    assert "matchedRequestIds" in CDP_SESSION_NODE
