"""Named Chrome lifecycle tests. No real browsers, agents or personal state."""

from __future__ import annotations

import os
import sqlite3
from types import SimpleNamespace

import pytest

from agent_browser import (
    bridge_reaper,
    browser_context,
    cdp,
    context_route,
    context_store,
    instance_reaper,
    instances,
    state_db,
    visibility,
)
from agent_browser import target_lifecycle as targets
from agent_browser.commands.bridge_cmds import cmd_chrome_visibility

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


@pytest.mark.parametrize("command", ["chrome-show", "chrome-hide"])
def test_window_commands_hold_port_guard_and_refresh_activity(lab, monkeypatch, command):
    def change(port, *, visible, on_created):
        assert port == PORT and visible == (command == "chrome-show")
        with pytest.raises(BlockingIOError), bridge_reaper.command_guard(port, exclusive=True):
            pytest.fail("reaper could acquire a port while changing its window")
        return {"ok": True}

    monkeypatch.setattr(instances.bridge, "set_chrome_visible", change)
    args = SimpleNamespace(command=command, label="alpha", func=cmd_chrome_visibility)
    assert context_route.dispatch(args) == 0
    assert bridge_reaper._marker(PORT).stat().st_mtime > 100


def test_instance_list_tracks_only_applied_visibility_changes(lab, monkeypatch):
    lab.add("beta", PORT + 1, "two")

    def modes():
        return {row["name"]: row["visible"] for row in instances.instance_list()["instances"]}

    def change(port, *, visible, on_created):
        assert port == PORT
        if visible:
            on_created("display")
        return {"ok": next(results), "visible": visible}

    results = iter([True, False, True, False])
    monkeypatch.setattr(instances.bridge, "set_chrome_visible", change)
    with bridge_reaper.command_guard(PORT):
        assert instances.set_instance_visible("alpha", visible=False)["error"] == "instance_busy"
    assert modes() == {"alpha": True, "beta": True}
    assert instances.set_instance_visible("alpha", visible=False)["ok"]
    assert not instances.set_instance_visible("alpha", visible=True)["ok"]
    assert instances.load_instances()["alpha"]["window_target_id"] == "display"
    assert modes() == {"alpha": False, "beta": True}
    assert instances.set_instance_visible("alpha", visible=True)["ok"]
    assert not instances.set_instance_visible("alpha", visible=False)["ok"]
    assert modes() == {"alpha": True, "beta": True}


def test_windowless_hide_does_not_create_a_page(lab, monkeypatch):
    monkeypatch.setattr(visibility, "IS_DARWIN", True)
    monkeypatch.setattr(cdp, "new_tab", lambda p: pytest.fail("unowned page"))
    calls = []
    monkeypatch.setattr(
        "agent_browser.darwin_chrome.set_app_foreground",
        lambda show, pid: calls.append((show, pid)) or {"ok": True, "hidden": True},
    )
    result = visibility.chrome_visibility_state(port=PORT, visible=False)
    assert result["ok"] and result["verified"] and calls == [(False, 400)]
    lab.now = 104
    assert not lab.tick() and lab.stopped == [PORT]


@pytest.mark.parametrize("case", ["blank", "another-blank", "navigated", "failed", "interrupted"])
def test_only_the_tool_created_untouched_window_can_expire(lab, monkeypatch, case):
    monkeypatch.setattr(visibility, "IS_DARWIN", True)
    monkeypatch.setattr("agent_browser.darwin_chrome.set_app_foreground", lambda *a, **k: {"ok": True})
    page = {"id": "created", "type": "page", "url": "about:blank"}

    def create(port):
        lab.tabs[port].append(page)
        return {"ok": True, "tab": page}

    def call(ws, method, params=None, **kwargs):
        if case == "interrupted":
            raise KeyboardInterrupt
        result = {"windowId": 1, "bounds": {"windowState": "normal"}}
        return {"ok": case != "failed", "response": {"result": result}}

    monkeypatch.setattr(cdp, "new_tab", create)
    monkeypatch.setattr(visibility, "_cdp", call)
    args = SimpleNamespace(command="chrome-show", label="alpha", func=cmd_chrome_visibility)
    if case == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            context_route.dispatch(args)
    else:
        assert context_route.dispatch(args) == (1 if case == "failed" else 0)
    lab.now = bridge_reaper._marker(PORT).stat().st_mtime + 1
    assert lab.tick() and not lab.stopped
    if case == "another-blank":
        lab.tabs[PORT].append({**page, "id": "manual"})
    if case == "navigated":
        lab.claim("sibling", ttl=5)
        page["url"] = "https://example.test/"
        assert lab.tick() and not lab.stopped
        page["url"] = "about:blank"
    lab.now += 10
    if case in {"another-blank", "navigated"}:
        assert lab.tick() and not lab.stopped
        lab.now += 10
        assert lab.tick() and not lab.stopped
    else:
        assert not lab.tick() and lab.stopped == [PORT]


def test_failed_stop_does_not_spin_with_zero_idle_delay(lab, monkeypatch):
    lab.idle = 0
    attempts = []
    monkeypatch.setattr(
        instances.bridge,
        "_terminate_stale_managed_chrome",
        lambda port: attempts.append(port) or {"ok": False, "port_alive": True},
    )
    assert lab.tick() and attempts == [PORT]
    lab.now += 5
    assert lab.tick() and attempts == [PORT]
    lab.now += 60
    assert lab.tick() and attempts == [PORT, PORT]


@pytest.mark.parametrize("case", ["empty", "user", "unknown", "busy", "hidden"])
def test_hidden_launch_records_outcome_and_only_rolls_back_a_proven_empty_instance(lab, monkeypatch, tmp_path, case):
    from contextlib import nullcontext

    monkeypatch.setattr(instances, "HOME", tmp_path)
    monkeypatch.setattr(instances.bridge, "find_chrome_binary", lambda: tmp_path / "chrome")
    monkeypatch.setattr(instances.bridge, "posix_spawn_chrome", lambda *a: None)
    monkeypatch.setattr(instances.bridge, "_load_unpacked_via_cdp", lambda *a: [{"ok": True}])
    monkeypatch.setattr(instances.bridge, "set_extension_health", lambda *a, **k: None)

    def hide(port, *, visible):
        assert port == PORT and not visible
        assert instances.load_instances()["alpha"]["visible"] is True
        return {"ok": case == "hidden", "visible": False}

    monkeypatch.setattr(instances.bridge, "set_chrome_visible", hide)
    monkeypatch.setattr(cdp, "wait_version", lambda p, **k: lab.identity[p])
    monkeypatch.setattr(instances, "_matches_profile", lambda *a: True)
    if case == "unknown":
        lab.tabs[PORT] = None
    if case == "user":
        lab.tabs[PORT].append({"id": "user", "type": "page", "url": "about:blank"})
    with bridge_reaper.command_guard(PORT) if case == "busy" else nullcontext():
        result = instances._instance_up_darwin(
            name="alpha",
            port=PORT,
            visible=False,
            stealth=False,
            proxy=None,
            instances={},
            ext_dest=tmp_path,
            ext_path=str(tmp_path),
        )
    assert result["ok"] == (case == "hidden")
    if not result["ok"]:
        assert result["error"] == "visibility_failed"
        assert result["running"] == ("alpha" in instances.load_instances()) == (case != "empty")
    if case != "empty":
        assert instances.instance_list()["instances"][0]["visible"] == (case != "hidden")
    assert lab.stopped == ([PORT] if case == "empty" else [])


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


@pytest.mark.parametrize("state", ["closing", "expired"])
def test_lost_keeper_is_reconciled_only_after_proof_of_disposal(lab, monkeypatch, state):
    key = context_store.pending(PORT, "/devtools/browser/one", 60)
    assert context_store.publish(key, context_id="lost")
    state_db.upsert_lease(
        {
            "owner": "session-" + context_store.SESSION_ID,
            "port": PORT,
            "leaseId": "L",
            "targetId": "T",
            "contextId": "lost",
        }
    )
    if state == "closing":
        context_store.closing(context_store.require("lost", PORT))
    else:
        with state_db.transaction() as conn:
            conn.execute("UPDATE context_leases SET updated_at=0 WHERE lease_id=?", (key,))
    monkeypatch.setattr(browser_context.Browser, "__init__", lambda self, p, b: None)
    monkeypatch.setattr(browser_context.Browser, "close", lambda self: None)
    replies = iter([{}, {"browserContextIds": ["lost"]}, {"browserContextIds": []}])
    monkeypatch.setattr(browser_context.Browser, "call", lambda self, method: next(replies))
    lab.now = 200
    for _ in range(2):
        assert lab.tick() and not lab.stopped
        assert context_store.owned(PORT) and state_db.read_leases(port=PORT)["leases"]
    assert lab.tick() and not lab.stopped
    assert not context_store.owned(PORT) and not state_db.read_leases(port=PORT)["leases"]
    lab.now += 4
    assert not lab.tick() and lab.stopped == [PORT] and not lab.closed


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
