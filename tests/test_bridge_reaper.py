from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_browser import bridge_reaper, context_route, context_store, state_db


def test_touch_uses_private_activity_marker(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    bridge_reaper.touch()
    marker = tmp_path / "managed-chrome-activity"
    assert marker.is_file() and marker.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("port, protects_browser", [(19221, True), (19222, True), (19232, False)])
@pytest.mark.parametrize("kind", ["tab", "context"])
def test_managed_ownership_covers_both_routes_only(monkeypatch, tmp_path, port, protects_browser, kind):
    monkeypatch.setattr(state_db, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DB_FILE", tmp_path / "state.sqlite3")
    assert not bridge_reaper._has_leases(19221, 19222)
    if kind == "tab":
        state_db.upsert_lease({"leaseId": "l", "targetId": "t", "owner": "session-test", "port": port})
    else:
        lease = context_store.pending(port, "browser", 60)
        assert bridge_reaper._has_leases(19221, 19222) is protects_browser
        assert context_store.publish(lease, context_id="context")
    assert bridge_reaper._has_leases(19221, 19222) is protects_browser


def test_has_leases_is_fail_closed(monkeypatch):
    def broken(**_):
        raise RuntimeError("locked")

    monkeypatch.setattr(state_db, "read_connection", broken)
    assert bridge_reaper._has_leases(19221, 19222)


def test_idle_clock_starts_when_last_lease_disappears(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    bridge_reaper.touch()
    os.utime(tmp_path / "managed-chrome-activity", (1, 1))
    now = 100.0

    def advance(seconds):
        nonlocal now
        now += seconds
        assert now <= 106

    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now, sleep=advance)
    monkeypatch.setattr(bridge_reaper, "time", clock)
    monkeypatch.setattr(bridge_reaper, "idle_seconds", lambda: 3)
    monkeypatch.setattr(bridge_reaper, "_has_leases", lambda direct, bridge: now < 102)
    checked, stopped = [], []
    monkeypatch.setattr(bridge_reaper, "_reap_expired", checked.append)
    monkeypatch.setattr("agent_browser.bridge_chrome._terminate_stale_managed_chrome", stopped.append)
    monkeypatch.setattr("agent_browser.bridge_chrome.stop_shim", stopped.append)
    bridge_reaper.run(19221, 19222)
    assert checked == [19221, 19222] * 6
    assert stopped == [19221, 19222]
    assert now == 105


def test_run_stops_only_after_no_lease_idle(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    bridge_reaper.touch()
    monkeypatch.setattr(bridge_reaper, "idle_seconds", lambda: 0)
    monkeypatch.setattr(bridge_reaper, "_has_leases", lambda *_: False)
    monkeypatch.setattr(bridge_reaper, "_reap_expired", lambda _: None)
    stopped = []
    monkeypatch.setattr("agent_browser.bridge_chrome.stop_shim", lambda _: None)
    monkeypatch.setattr(
        "agent_browser.bridge_chrome._terminate_stale_managed_chrome",
        lambda port: stopped.append(port) or {"ok": True, "terminated": 1},
    )
    bridge_reaper.run(19221, 19222)
    assert stopped == [19221]


@pytest.mark.parametrize("command", ["go", "bridge-up"])
def test_zero_idle_cannot_reap_during_startup(monkeypatch, tmp_path, command):
    """A go command starts Chrome before it can register its first page."""
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DB_FILE", tmp_path / "state.sqlite3")
    monkeypatch.setattr(bridge_reaper, "idle_seconds", lambda: 0)
    monkeypatch.setattr(bridge_reaper, "_reap_expired", lambda _: None)
    monkeypatch.setattr(
        context_route, "resolve_command_port", lambda _: {"ok": True, "port": context_route.BRIDGE_PORT}
    )
    stopped = []
    monkeypatch.setattr("agent_browser.bridge_chrome._terminate_stale_managed_chrome", stopped.append)
    monkeypatch.setattr("agent_browser.bridge_chrome.stop_shim", stopped.append)

    class Busy(Exception):
        pass

    def pause(_):
        raise Busy

    monkeypatch.setattr(bridge_reaper, "time", SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=pause))

    def launch(args):
        bridge_reaper.touch()
        with pytest.raises(Busy):
            bridge_reaper.run(context_route.CHROME_PORT, args.port)
        assert not stopped
        return 0

    args = SimpleNamespace(command=command, func=launch, port=context_route.BRIDGE_PORT, context="default")
    assert context_route.dispatch(args) == 0
    bridge_reaper.run(context_route.CHROME_PORT, args.port)
    assert stopped == [context_route.CHROME_PORT, args.port]


@pytest.mark.parametrize("change", ["activity", "lease"])
def test_idle_decision_rechecks_changes_before_shutdown(monkeypatch, tmp_path, change):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DB_FILE", tmp_path / "state.sqlite3")
    monkeypatch.setattr("agent_browser.bridge_chrome._terminate_stale_managed_chrome", lambda _: pytest.fail("stopped"))
    monkeypatch.setattr("agent_browser.bridge_chrome.stop_shim", lambda _: pytest.fail("stopped"))
    bridge_reaper.touch()
    stamp = bridge_reaper._marker().stat().st_mtime
    assert not bridge_reaper._has_leases(19221, 19222)
    if change == "activity":
        os.utime(bridge_reaper._marker(), (stamp + 1, stamp + 1))
    else:
        state_db.upsert_lease({"leaseId": "late", "targetId": "new", "owner": "session-test", "port": 19222})
    assert not bridge_reaper._stop_if_idle(19221, 19222, stamp)


def test_run_exits_when_state_directory_is_removed(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    bridge_reaper.touch()
    shutil.rmtree(tmp_path)
    monkeypatch.setattr(bridge_reaper, "START_TIMEOUT", 0)
    monkeypatch.setattr(bridge_reaper, "_reap_expired", lambda _: (_ for _ in ()).throw(AssertionError("must stop")))
    bridge_reaper.run(19221, 19222)
