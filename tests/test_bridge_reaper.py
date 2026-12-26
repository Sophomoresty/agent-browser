from __future__ import annotations

import shutil
from contextlib import nullcontext
from pathlib import Path

from agent_browser import bridge_reaper


def test_touch_uses_private_activity_marker(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    bridge_reaper.touch()
    marker = tmp_path / "managed-chrome-activity"
    assert marker.is_file() and marker.stat().st_mode & 0o077 == 0


def test_has_leases_is_fail_closed(monkeypatch):
    monkeypatch.setattr(bridge_reaper.state_db, "read_leases", lambda **_: {"leases": []})

    class Empty:
        def execute(self, *_):
            return self

        def fetchone(self):
            return None

    monkeypatch.setattr(bridge_reaper.state_db, "read_connection", lambda: nullcontext(Empty()))
    assert not bridge_reaper._has_leases(19221)

    def broken(**_):
        raise RuntimeError("locked")

    monkeypatch.setattr(bridge_reaper.state_db, "read_leases", broken)
    assert bridge_reaper._has_leases(19221)


def test_run_stops_only_after_no_lease_idle(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    bridge_reaper.touch()
    monkeypatch.setattr(bridge_reaper, "idle_seconds", lambda: 0)
    monkeypatch.setattr(bridge_reaper, "_has_leases", lambda _: False)
    monkeypatch.setattr(bridge_reaper, "_reap_expired", lambda _: None)
    stopped = []
    monkeypatch.setattr(
        "agent_browser.bridge_chrome._terminate_stale_managed_chrome",
        lambda port: stopped.append(port) or {"ok": True, "terminated": 1},
    )
    bridge_reaper.run(19221, 19222)
    assert stopped == [19221]


def test_run_exits_when_state_directory_is_removed(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bridge_reaper, "STATE_DIR", tmp_path)
    bridge_reaper.touch()
    shutil.rmtree(tmp_path)
    monkeypatch.setattr(bridge_reaper, "START_TIMEOUT", 0)
    monkeypatch.setattr(bridge_reaper, "_reap_expired", lambda _: (_ for _ in ()).throw(AssertionError("must stop")))
    bridge_reaper.run(19221, 19222)
