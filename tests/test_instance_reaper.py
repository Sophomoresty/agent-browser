"""Named Chrome lifecycle tests. No real browsers, agents or personal state."""

from __future__ import annotations

import os
import sqlite3
from types import SimpleNamespace

import pytest

from agent_browser import bridge_reaper, cdp, context_route, context_store, instance_reaper, instances, state_db
from agent_browser import target_lifecycle as targets

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires POSIX file locks")
PORT = 19231


@pytest.fixture
def lab(monkeypatch, tmp_path):
    import fcntl

    for module in (state_db, instances, bridge_reaper):
        monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DB_FILE", tmp_path / "state.sqlite3")
    monkeypatch.setattr(instances, "INSTANCES_FILE", tmp_path / "instances.json")
    monkeypatch.setattr(instances, "IS_DARWIN", True)
    monkeypatch.setattr(context_route, "IS_DARWIN", True)
    monkeypatch.setattr(bridge_reaper, "schedule_instances", lambda: None)
    monkeypatch.setattr(instances, "_port_process", lambda port: (400, 0.0))
    state = SimpleNamespace(now=100.0, idle=3, tabs={}, identity={}, stopped=[], closed=[], clocks={})
    monkeypatch.setattr(instance_reaper, "time", SimpleNamespace(time=lambda: state.now))
    monkeypatch.setattr(targets, "now_ts", lambda: state.now)
    monkeypatch.setattr(bridge_reaper, "idle_seconds", lambda: state.idle)
    monkeypatch.setattr(cdp, "version", lambda port: state.identity.get(port))
    monkeypatch.setattr(cdp, "tab_snapshot", lambda port: state.tabs[port])
    monkeypatch.setattr(cdp, "tabs", lambda port: state.tabs[port])
    monkeypatch.setattr(
        instances.bridge,
        "chrome_launch_diagnostics",
        lambda port: {"commandLine": f"--user-data-dir=profile-{port}"},
    )

    def add(name="alpha", port=PORT, browser_id="one"):
        data = instances.load_instances()
        path = "/devtools/browser/" + browser_id
        data[name] = {"port": port, "browser_id": path, "profile": f"profile-{port}"}
        instances.save_instances(data)
        state.tabs[port] = [{"id": "ext", "type": "service_worker"}, {"id": "internal", "type": "browser_ui"}]
        state.identity[port] = {"Browser": "Chrome", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}{path}"}
        bridge_reaper.touch(port)
        os.utime(bridge_reaper._marker(port), (state.now, state.now))

    def claim(tid, port=PORT, *, ttl=10, protected=False):
        state.tabs[port].append({"id": tid, "type": "page"})
        state_db.upsert_lease(
            {
                "leaseId": "L" + tid,
                "targetId": tid,
                "port": port,
                "owner": "session-" + tid,
                "ttlSec": ttl,
                "protected": protected,
                "updatedAt": state.now,
            }
        )

    def close(port, tid):
        state.closed.append((port, tid))
        state.tabs[port].remove({"id": tid, "type": "page"})
        return True

    def stop(port):
        state.stopped.append(port)
        del state.identity[port]
        return {"ok": True, "terminated": 1}

    monkeypatch.setattr(cdp, "close_tab", close)
    monkeypatch.setattr(instances.bridge, "_terminate_stale_managed_chrome", stop)
    monkeypatch.setattr("agent_browser.bridge_chrome.stop_shim", lambda p: pytest.fail("unrelated default bridge"))
    add()
    with (tmp_path / "instance-reaper.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state.tick = lambda: instance_reaper._tick(lock.fileno(), state.clocks)
        state.claim, state.add = claim, add
        yield state


def test_only_background_targets_remain_after_last_page(lab):
    lab.claim("one")
    assert instances.instance_list()["instances"][0]["tabs"] == 1
    assert lab.tick() and not lab.closed
    lab.now = 112
    assert lab.tick() and lab.closed == [(PORT, "one")] and not lab.stopped
    assert instances.instance_list()["instances"][0]["tabs"] == 0
    assert not state_db.read_leases(port=PORT)["leases"]
    lab.now = 114
    assert lab.tick()
    lab.now = 115
    assert not lab.tick() and lab.stopped == [PORT] and not instances.load_instances()


def test_one_worker_retires_empty_instances_independently(lab):
    lab.add("beta", PORT + 1, "two")
    lab.claim("long", ttl=60)
    lab.now = 104
    assert lab.tick() and lab.stopped == [PORT + 1] and not lab.closed
    assert list(instances.load_instances()) == ["alpha"]
    lab.tabs[PORT].pop()
    assert lab.tick() and not state_db.read_leases(port=PORT)["leases"]
    lab.now = 107
    assert not lab.tick() and lab.stopped == [PORT + 1, PORT]


def test_worker_failure_prevents_creating_an_unmanaged_instance(lab, monkeypatch, tmp_path):
    monkeypatch.setattr(instances, "prepare_instance_extension", lambda *_: (tmp_path, str(tmp_path)))
    monkeypatch.setattr(instances, "_instance_up_darwin", lambda **kw: pytest.fail("must not launch Chrome"))
    monkeypatch.setattr(bridge_reaper, "schedule_instances", lambda: (_ for _ in ()).throw(OSError("denied")))
    result = instances.instance_up("beta")
    assert result["error"] == "instance_reaper_unavailable" and not result["running"]
    assert set(instances.load_instances()) == {"alpha"}


def test_shared_worker_honors_each_launch_timeout(lab):
    lab.add("beta", PORT + 1, "second")
    entries = instances.load_instances()
    entries["alpha"]["idle_shutdown_sec"] = 0
    entries["beta"]["idle_shutdown_sec"] = 60
    instances.save_instances(entries)
    assert lab.tick() and lab.stopped == [PORT]
    assert instances.instance_list()["instances"][0]["idleShutdownSec"] == 60
    lab.now = 159
    assert lab.tick()
    lab.now = 160
    assert not lab.tick() and lab.stopped == [PORT, PORT + 1]


def test_guard_rechecks_direct_port_browser_identity(lab):
    lab.identity[PORT]["webSocketDebuggerUrl"] = f"ws://127.0.0.1:{PORT}/devtools/browser/recycled"
    args = SimpleNamespace(command="go", label=None, port=PORT)
    with pytest.raises(context_store.ContextError, match="instance_changed"), context_route._guard(args):
        pytest.fail("must not dispatch a page command")


@pytest.mark.parametrize(
    "case", ["protected", "unowned", "other", "pending", "context", "unreadable", "mismatch", "inconsistent"]
)
def test_never_signal_a_busy_or_unverified_browser(lab, monkeypatch, case):
    if case == "protected":
        lab.claim("borrowed", protected=True)
    elif case in {"unowned", "other"}:
        lab.tabs[PORT].append({"type": "page" if case == "unowned" else "webview", "id": "user"})
    elif case in {"pending", "context"}:
        key = context_store.pending(PORT, "/devtools/browser/one", 60)
        if case == "context":
            assert context_store.publish(key, context_id="C")
    elif case == "unreadable":
        lab.tabs[PORT] = None
    elif case == "mismatch":
        lab.claim("expired")
        lab.identity[PORT]["webSocketDebuggerUrl"] = f"ws://127.0.0.1:{PORT}/devtools/browser/different"
    elif case == "inconsistent":
        monkeypatch.setattr(
            state_db, "read_connection", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("locked"))
        )
    lab.now = 1000
    assert lab.tick() is (case != "mismatch")
    assert not lab.closed and not lab.stopped and "alpha" in instances.load_instances()


@pytest.mark.parametrize("label", ["alpha", None])
def test_inflight_command_shields_leases_and_only_its_instance(lab, label):
    lab.claim("expired")
    lab.add("beta", PORT + 1, "second")
    lab.now = 120
    args = SimpleNamespace(command="go", label=label, port=PORT)
    with context_route._guard(args):
        assert lab.tick() and lab.stopped == [PORT + 1] and not lab.closed
        assert instances.instance_down("alpha")["error"] == "instance_busy"
    assert bridge_reaper._marker(PORT).stat().st_mtime > 100
    assert lab.tick() and lab.closed == [(PORT, "expired")]


def test_observation_does_not_postpone_shutdown(lab):
    for command in ("tabs", "target", "session"):
        args = SimpleNamespace(
            command=command, label="alpha", port=PORT, target_command="current", session_command="current"
        )
        with context_route._guard(args):
            assert lab.tick()
    assert bridge_reaper._marker(PORT).stat().st_mtime == 100
    lab.now = 103
    assert not lab.tick()


def test_keep_new_page_that_appears_during_final_check(lab, monkeypatch):
    lab.now = 104
    replies = iter([[], [{"type": "page", "id": "manual"}]])
    monkeypatch.setattr(cdp, "tab_snapshot", lambda p: next(replies))
    assert lab.tick() and not lab.stopped


def test_reconcile_manual_quit_and_dead_leases_without_signalling(lab, monkeypatch):
    lab.claim("old")
    del lab.identity[PORT]
    assert lab.tick() and not lab.stopped  # The process is still present.
    monkeypatch.setattr(
        instances.bridge, "chrome_launch_diagnostics", lambda p: {"error": "managed Chrome process not found"}
    )
    assert not lab.tick()
    assert not lab.stopped and not state_db.read_leases(port=PORT)["leases"]
    assert not instances.load_instances()


@pytest.mark.parametrize("saw_quit", [True, False])
def test_context_on_quit_cannot_pin_a_reused_port(lab, monkeypatch, saw_quit):
    lab.add("beta", PORT + 1, "two")
    for port, browser, cid in ((PORT, "one", "old"), (PORT + 1, "two", "other")):
        key = context_store.pending(port, "/devtools/browser/" + browser, 60)
        assert context_store.publish(key, context_id=cid)
        state_db.upsert_lease(
            {
                "owner": "session-" + context_store.SESSION_ID,
                "port": port,
                "leaseId": "lease-" + cid,
                "targetId": "tab-" + cid,
                "contextId": cid,
            }
        )
    if saw_quit:
        del lab.identity[PORT]
        assert lab.tick() and context_store.owned(PORT)  # CDP unavailable but process still alive.
        with monkeypatch.context() as mp:
            mp.setattr(
                instances.bridge, "chrome_launch_diagnostics", lambda p: {"error": "managed Chrome process not found"}
            )
            assert lab.tick() and not context_store.owned(PORT)
            assert not state_db.read_leases(port=PORT)["leases"]

    lab.add(browser_id="next")
    lab.now = 200
    assert lab.tick()
    assert [r["context_id"] for r in context_store.owned()] == ["other"]
    assert [r["targetId"] for r in state_db.read_leases()["leases"]] == ["tab-other"]
    lab.now = 205
    assert lab.tick() and lab.stopped == [PORT] and not lab.closed


def test_abandoned_creation_expires_but_current_browser_context_is_kept(lab):
    pending = context_store.pending(PORT, "/devtools/browser/one", 60)
    active = context_store.pending(PORT, "/devtools/browser/one", 60)
    assert context_store.publish(active, context_id="current")
    with state_db.transaction() as conn:
        conn.execute("UPDATE context_leases SET updated_at=0 WHERE lease_id=?", (pending,))
    lab.now = 200
    assert lab.tick() and not lab.stopped
    with state_db.read_connection() as conn:
        assert [r[0] for r in conn.execute("SELECT lease_id FROM context_leases")] == [active]


def test_explicit_exit_removes_only_that_instances_page_state(lab):
    lab.add("beta", PORT + 1, "b")
    lab.claim("one")
    lab.claim("two", PORT + 1)
    assert instances.instance_down("alpha")["ok"]
    assert [row["targetId"] for row in state_db.read_leases()["leases"]] == ["two"]
    assert lab.stopped == [PORT]


def test_renewed_activity_and_generation_reset_independent_idle_windows(lab):
    lab.now = 102
    assert lab.tick()
    lab.add(browser_id="replacement")
    lab.now = 104
    assert lab.tick() and not lab.stopped
    assert set(lab.clocks) == {(PORT, "/devtools/browser/replacement")}
    os.utime(bridge_reaper._marker(PORT), (104, 104))
    lab.now = 106
    assert lab.tick()
    lab.now = 107
    assert not lab.tick() and lab.stopped == [PORT]
