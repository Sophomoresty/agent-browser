"""Darwin path, cookie-setup, identity, and visibility regressions."""

from __future__ import annotations

import argparse
import json

from agent_browser.config import CHROME_PORT
from agent_browser.identity import derive_session_id


def test_cookie_setup_darwin_disabled_by_default(monkeypatch, capsys):
    from agent_browser.commands import tasks

    monkeypatch.setattr(tasks, "IS_DARWIN", True)
    monkeypatch.delenv("AGENT_BROWSER_COOKIE_SETUP_MAIN", raising=False)
    args = argparse.Namespace(compact=True)
    code = tasks.cmd_cookie_setup(args)
    out = json.loads(capsys.readouterr().out)
    assert code != 0
    assert out["ok"] is False
    assert out["failure"]["error_class"] == "cookie_setup_main_chrome_disabled"
    assert "extensionDir" not in (out.get("data") or {})


def test_cookie_setup_status_darwin_disabled(monkeypatch, capsys):
    from agent_browser.commands import tasks

    monkeypatch.setattr(tasks, "IS_DARWIN", True)
    monkeypatch.delenv("AGENT_BROWSER_COOKIE_SETUP_MAIN", raising=False)
    args = argparse.Namespace(compact=True)
    code = tasks.cmd_cookie_setup_status(args)
    out = json.loads(capsys.readouterr().out)
    assert code != 0
    assert out["failure"]["error_class"] == "cookie_setup_main_chrome_disabled"


def test_uploads_darwin_uses_posix_path(monkeypatch, tmp_path):
    from agent_browser import uploads

    monkeypatch.setattr(uploads, "IS_DARWIN", True)
    source = tmp_path / "photo.png"
    source.write_bytes(b"png")
    result = uploads.prepare_upload_files([str(source)])
    assert result["ok"] is True
    assert result["windowsPaths"] == [str(source.resolve())]
    assert "AppData" not in result["windowsPaths"][0]


def test_downloads_darwin_uses_posix_path(monkeypatch, tmp_path):
    from agent_browser import downloads

    monkeypatch.setattr(downloads, "IS_DARWIN", True)
    output = tmp_path / "out" / "file.bin"
    paths = downloads._prepare_download_paths(output)
    assert paths["copy_back"] is False
    assert paths["expected"] == output
    assert paths["download_dir_win"] == str(output.parent)
    assert "AppData" not in str(paths["download_dir_win"])


def test_derive_session_id_prefers_codex_env(monkeypatch):
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-abc")
    monkeypatch.delenv("AB_SESSION_ID", raising=False)
    assert derive_session_id().startswith("codex-thread-")


def test_derive_session_id_skips_uv_and_binds_grok(monkeypatch):
    from agent_browser import identity

    monkeypatch.delenv("CODEX_AGENT_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("AB_SESSION_ID", raising=False)
    chain = {
        10: ("/venv/bin/python3", 11),
        11: ("uv", 12),
        12: ("/bin/zsh", 13),
        13: ("grok", 1),
    }
    monkeypatch.setattr(identity.os, "getppid", lambda: 10)
    monkeypatch.setattr(identity, "_read_proc_identity", lambda pid: chain.get(pid))
    monkeypatch.setattr(identity, "_read_proc_starttime", lambda pid: 99 if pid == 13 else 1)
    sid = identity.derive_session_id()
    assert sid.startswith("proc-grok-13-")
    assert "99" in sid


def test_derive_session_id_fallback_skips_uv_to_shell(monkeypatch):
    from agent_browser import identity

    monkeypatch.delenv("CODEX_AGENT_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("AB_SESSION_ID", raising=False)
    chain = {
        10: ("uv", 12),
        12: ("/bin/zsh", 1),
    }
    monkeypatch.setattr(identity.os, "getppid", lambda: 10)
    monkeypatch.setattr(identity, "_read_proc_identity", lambda pid: chain.get(pid))
    monkeypatch.setattr(identity, "_read_proc_starttime", lambda pid: 77 if pid == 12 else 1)
    sid = identity.derive_session_id()
    assert sid.startswith("proc-shell-12-")
    assert "77" in sid


def test_derive_session_id_uses_ps_lstart_not_zero(monkeypatch):
    monkeypatch.delenv("CODEX_AGENT_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("AB_SESSION_ID", raising=False)
    monkeypatch.setattr("agent_browser.identity._read_linux_starttime", lambda pid: None)
    monkeypatch.setattr("agent_browser.identity._ps_lstart", lambda pid: "Sun Aug 23 12:00:00 2026")
    monkeypatch.setattr("agent_browser.identity._read_proc_identity", lambda pid: None)
    sid = derive_session_id()
    assert sid.startswith("proc-shell-")
    assert not sid.endswith("-0")


def test_foreground_unhide_uses_perform_selector():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "agent_browser" / "darwin_chrome.py").read_text(encoding="utf-8")
    body = src.split("def set_app_foreground", 1)[1].split("def set_profile_display_name", 1)[0]
    assert 'performSelector($.NSSelectorFromString("unhide"))' in body
    assert 'performSelector($.NSSelectorFromString("hide"))' in body
    assert "a.unhide;" not in body
    assert "a.hide;" not in body


def test_visibility_instance_port_skips_bundle_unhide(monkeypatch):
    from agent_browser import visibility

    calls = []
    monkeypatch.setattr(visibility, "IS_DARWIN", True)
    monkeypatch.setattr(
        visibility.cdp,
        "version",
        lambda port: {"webSocketDebuggerUrl": "ws://127.0.0.1/devtools/browser"},
    )
    monkeypatch.setattr(
        visibility.cdp,
        "tabs",
        lambda port: [{"type": "page", "id": "T1", "webSocketDebuggerUrl": "ws://127.0.0.1/page"}],
    )

    def fake_cdp(ws, method, params=None, timeout=5.0):
        if method == "Browser.getWindowForTarget":
            return {"ok": True, "response": {"result": {"windowId": 7}}}
        if method == "Browser.setWindowBounds":
            return {"ok": True, "response": {"result": {}}}
        if method == "Browser.getWindowBounds":
            return {"ok": True, "response": {"result": {"bounds": {"windowState": "normal"}}}}
        if method == "Emulation.setFocusEmulationEnabled":
            return {"ok": True, "response": {"result": {}}}
        return {"ok": False}

    monkeypatch.setattr(visibility, "_cdp", fake_cdp)

    def boom(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("set_app_foreground must not run for instance ports")

    monkeypatch.setattr("agent_browser.darwin_chrome.set_app_foreground", boom)
    result = visibility.chrome_visibility_state(port=19231, visible=True)
    assert result["ok"] is True
    assert calls == []


def test_terminate_stale_chrome_posix_pgrep_uses_dashdash(monkeypatch):
    from agent_browser.bridge import _terminate_stale_chrome_posix

    seen = []

    class _Proc:
        stdout = ""

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return _Proc()

    monkeypatch.setattr("agent_browser.bridge_chrome.subprocess.run", fake_run)
    monkeypatch.setattr("agent_browser.bridge_chrome.cdp.version", lambda port: None)
    result = _terminate_stale_chrome_posix(19231)
    assert result["ok"] is True
    assert result["port_alive"] is False
    assert seen
    assert seen[0][:3] == ["pgrep", "-f", "--"]
    assert seen[0][3] == "remote-debugging-port=19231"
    assert not str(seen[0][3]).startswith("-")


def test_terminate_reports_failure_if_port_stays_up(monkeypatch):
    from agent_browser.bridge import _terminate_stale_chrome_posix

    class _Proc:
        stdout = ""

    monkeypatch.setattr("agent_browser.bridge_chrome.subprocess.run", lambda *a, **k: _Proc())
    monkeypatch.setattr("agent_browser.bridge_chrome.cdp.version", lambda port: {"Browser": "Chrome"})
    result = _terminate_stale_chrome_posix(19231)
    assert result["ok"] is False
    assert result["port_alive"] is True


def test_instance_down_keeps_registry_if_chrome_alive(monkeypatch):
    from agent_browser import instances

    store = {"e2eb": {"port": 19232}}
    monkeypatch.setattr(instances, "load_instances", lambda: store)
    saved = []
    monkeypatch.setattr(instances, "save_instances", lambda data: saved.append(dict(data)))
    monkeypatch.setattr(
        instances.bridge,
        "_terminate_stale_managed_chrome",
        lambda port: {"ok": False, "terminated": 0, "port_alive": True},
    )
    monkeypatch.setattr(instances.cdp, "version", lambda port: {"Browser": "Chrome"})
    result = instances.instance_down("e2eb")
    assert result["ok"] is False
    assert result["error"] == "instance_still_running"
    assert saved == []
    assert "e2eb" in store


def test_auto_recover_does_not_delayed_start_after_extension_load_failed(monkeypatch):
    from agent_browser import auto_recover

    monkeypatch.setattr(auto_recover.cdp, "version", lambda port: None)
    monkeypatch.setattr(
        "agent_browser.bridge.ensure_bridge",
        lambda port=None, **k: {"ok": False, "error": "extension_load_failed"},
    )
    result = auto_recover.ensure_bridge(19221)
    assert result["ok"] is False
    assert result["error"] == "extension_load_failed"


def test_auto_recover_instance_port_does_not_start_managed(monkeypatch):
    from agent_browser import auto_recover

    called = []
    monkeypatch.setattr(auto_recover.cdp, "version", lambda port: None)
    monkeypatch.setattr("agent_browser.bridge.ensure_bridge", lambda **k: called.append(k) or {"ok": True})
    result = auto_recover.ensure_bridge(19231)
    assert result["ok"] is False
    assert result["error"] == "instance_not_running"
    assert called == []


def test_auto_recover_rejects_existing_unhealthy_leftover(monkeypatch, tmp_path):
    from agent_browser import auto_recover, bridge

    monkeypatch.setattr(bridge, "STATE_DIR", tmp_path)
    bridge.set_extension_health(19221, ok=False, error="extension_load_failed")
    monkeypatch.setattr(auto_recover.cdp, "version", lambda port: {"Browser": "Chrome"})
    monkeypatch.setattr(bridge, "_terminate_stale_chrome_posix", lambda port: {"ok": False, "terminated": 0, "port_alive": True})
    started = []
    monkeypatch.setattr("agent_browser.bridge.ensure_bridge", lambda **k: started.append(k) or {"ok": True})
    result = auto_recover.ensure_bridge(19221)
    assert result["ok"] is False
    assert result["error"] == "extension_load_failed"
    assert result.get("leftover") is True
    assert started == []


def test_auto_recover_existing_healthy_chrome_is_ok(monkeypatch, tmp_path):
    from agent_browser import auto_recover, bridge

    monkeypatch.setattr(bridge, "STATE_DIR", tmp_path)
    bridge.set_extension_health(19221, ok=True)
    monkeypatch.setattr(auto_recover.cdp, "version", lambda port: {"Browser": "Chrome"})
    result = auto_recover.ensure_bridge(19221)
    assert result == {"ok": True, "source": "existing"}


def test_extension_health_roundtrip(tmp_path, monkeypatch):
    from agent_browser import bridge

    monkeypatch.setattr(bridge, "STATE_DIR", tmp_path)
    assert bridge.extension_port_unhealthy(19221) is False
    bridge.set_extension_health(19221, ok=False, error="extension_load_failed")
    assert bridge.extension_port_unhealthy(19221) is True
    bridge.set_extension_health(19221, ok=True)
    assert bridge.extension_port_unhealthy(19221) is False


def test_find_chrome_binary_darwin_does_not_use_system_chrome(monkeypatch):
    from agent_browser import bridge

    monkeypatch.setattr(bridge, "IS_DARWIN", True)
    monkeypatch.delenv("AGENT_BROWSER_CHROME_BINARY", raising=False)
    monkeypatch.setattr("agent_browser.darwin_chrome.ensure_test_chrome_app", lambda: {"ok": False, "error": "missing"})
    monkeypatch.setattr("agent_browser.darwin_chrome.test_chrome_binary", lambda: None)
    assert bridge.find_chrome_binary() is None


def test_visibility_managed_port_may_unhide(monkeypatch):
    from agent_browser import visibility

    calls = []
    monkeypatch.setattr(visibility, "IS_DARWIN", True)
    monkeypatch.setattr(
        visibility.cdp,
        "version",
        lambda port: {"webSocketDebuggerUrl": "ws://127.0.0.1/devtools/browser"},
    )
    monkeypatch.setattr(
        visibility.cdp,
        "tabs",
        lambda port: [{"type": "page", "id": "T1", "webSocketDebuggerUrl": "ws://127.0.0.1/page"}],
    )

    def fake_cdp(ws, method, params=None, timeout=5.0):
        if method == "Browser.getWindowForTarget":
            return {"ok": True, "response": {"result": {"windowId": 7}}}
        if method == "Browser.setWindowBounds":
            return {"ok": True, "response": {"result": {}}}
        if method == "Browser.getWindowBounds":
            return {"ok": True, "response": {"result": {"bounds": {"windowState": "normal"}}}}
        if method == "Emulation.setFocusEmulationEnabled":
            return {"ok": True, "response": {"result": {}}}
        return {"ok": False}

    monkeypatch.setattr(visibility, "_cdp", fake_cdp)
    monkeypatch.setattr(
        "agent_browser.bridge.chrome_launch_diagnostics",
        lambda port: {"ok": True, "processId": 4242, "port": port},
    )
    monkeypatch.setattr(
        "agent_browser.darwin_chrome.set_app_foreground",
        lambda visible, pid=None: calls.append((visible, pid))
        or {"ok": True, "hidden": not visible, "transport": "nsrunningapplication"},
    )
    result = visibility.chrome_visibility_state(port=CHROME_PORT, visible=True)
    assert result["ok"] is True
    assert calls == [(True, 4242)]


def test_posix_chrome_args_darwin_hidden_skips_minus_32000(monkeypatch, tmp_path):
    from agent_browser import bridge

    monkeypatch.setattr(bridge, "IS_DARWIN", True)
    args = bridge.posix_chrome_args(
        port=19221,
        profile=tmp_path,
        ext_paths=[],
        proxy=None,
        visible=False,
        stealth=False,
    )
    assert "--window-position=-32000,-32000" not in args
    assert "--window-position=200,100" in args
