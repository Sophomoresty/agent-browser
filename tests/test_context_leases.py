"""Offline tests for fencing, exact disposal and reclaiming lost contexts."""

from __future__ import annotations

import argparse
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_browser import auto_recover, browser_context, cdp, cli, context_keeper, context_route, context_store
from agent_browser import state_db as db
from agent_browser import target_lifecycle as targets
from agent_browser.commands import cdp_cmds, tabs
from agent_browser.config import SESSION_ID
from agent_browser.context_store import ContextError

PORT = 19222
BROWSER = "/devtools/browser/test"
OWNER = "session-" + SESSION_ID


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "STATE_DIR", tmp_path)
    monkeypatch.setattr(db, "STATE_DB_FILE", tmp_path / "state.sqlite3")
    monkeypatch.setenv("AB_SESSION_ID", SESSION_ID)
    monkeypatch.setattr(cdp.urllib.request, "urlopen", lambda *a, **k: pytest.fail("unexpected network"))
    monkeypatch.setattr(targets, "ppid_fingerprint", lambda: (1, 1))
    db.register_session()


def scope(cid="C", ttl=10, port=PORT):
    key = context_store.pending(port, BROWSER, ttl)
    assert context_store.publish(key, context_id=cid)
    return context_store.require(cid, port)


def claim(tid, context="", port=PORT, role="primary"):
    return targets.register_target_lease({"id": tid}, owner=OWNER, context_id=context, port=port, role=role)


def test_upgrade_keeps_v2_leases_shared():
    claim("old")
    with db.transaction() as conn:
        conn.execute("DROP TABLE context_leases")
        conn.execute("ALTER TABLE leases DROP COLUMN context_id")
        conn.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
    assert "contextId" not in targets.lease_for_target("old")
    assert not context_store.owned()
    assert db.get_meta("schema_version") == "3"


def test_primary_per_context_with_shared_capacity_and_independent_cleanup():
    row = scope()
    scope("D")
    for tid, cid in [("public", ""), ("first", "C"), ("parallel", "D"), ("second", "C")]:
        claim(tid, cid)
    leases = db.read_leases()["leases"]
    assert {t["targetId"] for t in leases if t["role"] == "primary"} == {"public", "second", "parallel"}
    assert all(t["ttlSec"] == 10 for t in leases if t.get("contextId"))
    assert not db.delete_session(SESSION_ID)
    db.write_session_state(f"refs:{PORT}", {"targetId": "second", "refs": ["private"]})
    db.write_session_state("refs:9", {"targetId": "other"})
    assert set(context_store.forget(row)) == {"first", "second"}
    assert db.read_session_state(f"refs:{PORT}", {}) == {"contextGone": "C"}
    assert db.read_session_state("refs:9", {}) == {"targetId": "other"}
    assert set(db.read_owned_tabs()) == {"parallel", "public"}
    with pytest.raises(ContextError, match="context_lease_changed"):
        context_store.forget(row)


def test_cross_scope_claim_and_released_request_fail_closed():
    row = scope()
    claim("private", "C")
    with pytest.raises(ContextError, match="context_lease_mismatch"):
        context_store.require("C", PORT, session="foreign")
    with pytest.raises(ContextError, match="context_lease_mismatch"):
        context_store.require("C", PORT + 1)
    with pytest.raises(RuntimeError, match="target_context_mismatch"):
        claim("private")
    with pytest.raises(RuntimeError, match="context_lease_mismatch"):
        db.upsert_lease(
            {
                "leaseId": "unused",
                "targetId": "x",
                "contextId": "C",
                "sessionId": "other",
                "owner": "session-other",
                "port": PORT,
            }
        )
    context_store.closing(row)
    with pytest.raises(RuntimeError, match="context_lease_mismatch"):
        claim("another", "C")
    key = context_store.pending(PORT, BROWSER, 30)
    context_store.cancel(key)
    assert not context_store.publish(key, context_id="late")


@pytest.mark.parametrize(
    "value",
    [
        {},
        None,
        "not-json",
        {"webSocketDebuggerUrl": "ws://[broken"},
        {"webSocketDebuggerUrl": "ws://localhost:invalid/devtools/browser/id"},
        {"webSocketDebuggerUrl": "ws://localhost:19221/devtools/browser/id"},
        {"webSocketDebuggerUrl": "ws://remote.invalid:19222/devtools/browser/id"},
        {"webSocketDebuggerUrl": "ws://127.0.0.1:19222/devtools/page/id"},
    ],
)
def test_only_local_browser_endpoint(monkeypatch, value):
    monkeypatch.setattr(cdp, "version", lambda port: value)
    with pytest.raises(ContextError, match="browser_endpoint_unavailable"):
        browser_context.endpoint(PORT)


@pytest.mark.parametrize(
    ("op", "data"),
    [
        ("ids", {}),
        ("ids", {"browserContextIds": "C"}),
        ("ids", {"browserContextIds": [""]}),
        ("targets", {"targetInfos": [{}]}),
        ("targets", {"targetInfos": [{"targetId": "A", "type": "page"}]}),
    ],
)
def test_missing_inventory_is_not_proof_of_disposal(op, data):
    client = object.__new__(browser_context.Browser)
    client.call = Mock(return_value=data)
    with pytest.raises(ContextError):
        getattr(client, op)()


def fake_browser(monkeypatch):
    client = Mock()
    client.targets.return_value = {
        "a": {"type": "page", "browserContextId": "C"},
        "f": {"type": "iframe", "browserContextId": "C"},
        "other": {"type": "page", "browserContextId": "D"},
    }
    client.ids.return_value = {"C", "D"}
    monkeypatch.setattr(browser_context, "endpoint", lambda port: BROWSER)
    monkeypatch.setattr(browser_context, "Browser", Mock(return_value=client))
    return client


@pytest.mark.parametrize("lost_ack", [True, False])
def test_confirm_dispose_without_replay(monkeypatch, lost_ack):
    row = scope()
    claim("a", "C")
    client = fake_browser(monkeypatch)
    client.ids.side_effect = [{"C", "D"}, {"D"}]
    if lost_ack:
        client.call.side_effect = ContextError("context_cdp_unconfirmed")
    result = browser_context.dispose(row)
    assert result["disposed"] and result["closedTabs"] == ["a"] and result["leasesRemoved"] == 1
    client.call.assert_called_once_with("Target.disposeBrowserContext", browserContextId="C")
    assert not context_store.owned()


def test_disposal_failure_remains_recoverable(monkeypatch):
    row = scope()
    claim("a", "C")
    client = fake_browser(monkeypatch)
    with pytest.raises(ContextError, match="context_disposal_unconfirmed"):
        browser_context.dispose(row)
    assert context_store.require("C", PORT)["error"] == "context_closing"
    assert targets.lease_for_target("a")
    client.ids.return_value = {"D"}
    assert browser_context.dispose(row)["reason"] == "already_gone"
    assert not targets.lease_for_target("a") and client.call.call_count == 1


def test_wrong_target_and_replaced_browser_never_receive_commands(monkeypatch):
    row = scope()
    client = fake_browser(monkeypatch)
    with pytest.raises(ContextError, match="target_context_mismatch"):
        browser_context.check(row, target_id="other")
    monkeypatch.setattr(browser_context, "endpoint", lambda port: "/devtools/browser/restart")
    assert browser_context.dispose(row)["reason"] == "browser_replaced"
    client.call.assert_not_called()


def test_new_page_only_navigates_after_membership(monkeypatch):
    scope()
    client = fake_browser(monkeypatch)
    client.call.return_value = {"targetId": "other"}
    with pytest.raises(ContextError, match="context_page_unconfirmed"):
        browser_context.new_page(PORT, "C")
    client.call.assert_called_once_with(
        "Target.createTarget", url="about:blank", background=True, focus=False, browserContextId="C"
    )


def test_popup_requires_owner_and_same_context(monkeypatch):
    scope()
    claim("a", "C")
    snap = {
        k: {"type": "page", "browserContextId": v, "openerId": "a"}
        for k, v in [("a", "C"), ("popup", "C"), ("other", "D"), ("default", "public")]
    }
    snap["foreign"] = {"type": "page", "browserContextId": "D"}
    snap["stranger"] = {**snap["popup"], "openerId": "foreign"}
    snap["noopener"] = {"type": "page", "browserContextId": "C"}
    snap["unowned"] = {"type": "page", "browserContextId": "public"}
    assert auto_recover._adopt_owned_popups(PORT, snapshot=(snap, {"C", "D"})) == ["popup", "noopener"]
    assert targets.lease_for_target("popup")["ttlSec"] == 10
    assert targets.lease_for_target("popup")["contextId"] == "C"


def test_last_popup_in_owned_context_survives_lost_parent():
    row = scope()
    claim("gone", "C")
    context_store.reconcile_pages(row, {"popup", "noopener"})
    assert not db.read_leases()["leases"]
    snap = {
        tid: {"type": "page", "browserContextId": cid, "openerId": opener}
        for tid, cid, opener in [
            ("popup", "C", "gone"),
            ("noopener", "C", ""),
            ("shared", "public", "gone"),
            ("other", "D", "gone"),
        ]
    }
    assert auto_recover._adopt_owned_popups(PORT, snapshot=(snap, {"C", "D"})) == ["popup", "noopener"]
    assert targets.lease_for_target("popup")["policy"] == "context-owned"
    assert targets.lease_for_target("noopener")["contextId"] == "C"


def test_busy_session_or_renewed_deadline_skips_collection(monkeypatch):
    row = scope()
    client = fake_browser(monkeypatch)
    monkeypatch.setattr(context_keeper, "dispose", Mock())
    with db.read_connection() as conn:
        assert context_keeper._sweep(conn, row["lease_id"], client)
        conn.execute("UPDATE context_leases SET updated_at=?", (time.time() - 100,))
        with monkeypatch.context() as m:
            m.setattr(context_store, "session_guard", Mock(side_effect=BlockingIOError()))
            assert context_keeper._sweep(conn, row["lease_id"], client)
        context_keeper.dispose.assert_not_called()
        assert not context_keeper._sweep(conn, row["lease_id"], client)
        assert context_keeper.dispose.call_args.kwargs == {"reason": "idle"}


@pytest.mark.parametrize("publish", [True, False])
def test_keeper_only_keeps_confirmed_live_requests(monkeypatch, publish):
    key = context_store.pending(PORT, BROWSER, 60)
    with db.read_connection() as conn:
        row = conn.execute("SELECT * FROM context_leases WHERE lease_id=?", (key,)).fetchone()
    client = fake_browser(monkeypatch)
    client.call.return_value = {"browserContextId": "C"}
    monkeypatch.setattr(context_keeper, "endpoint", lambda port: BROWSER)
    monkeypatch.setattr(context_keeper, "Browser", Mock(return_value=client))
    if not publish:
        context_store.cancel(key)
    result = context_keeper._open(row)
    client.call.assert_called_once_with("Target.createBrowserContext", disposeOnDetach=True)
    assert (result is client) == publish
    assert client.close.called != publish


def test_context_guarded_session_destroy_retains_other_ports(capsys):
    scope(port=1)
    claim("other", port=2)
    args = argparse.Namespace(session_command="destroy", name=SESSION_ID, scoped_destroy=True, port=1, force=True)
    assert tabs.cmd_session(args) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "session_scope_mismatch"
    assert targets.lease_for_target("other") and context_store.owned(1)


def test_destroy_returns_borrowed_tab_without_close(monkeypatch, capsys):
    targets.register_target_lease({"id": "borrowed"}, purpose="adopt", protected=True, port=PORT)
    monkeypatch.setattr(cdp, "close_tab", Mock(side_effect=AssertionError("borrowed page must survive")))
    assert tabs.cmd_session(argparse.Namespace(session_command="destroy", name=SESSION_ID, force=True)) == 0
    assert json.loads(capsys.readouterr().out)["data"]["releasedTabs"] == ["borrowed"]


@pytest.mark.parametrize(
    "flags",
    [
        ["--context", "new", "--new-tab"],
        ["--context", "C", "--tab", "T"],
        ["--context", ""],
        ["--context-ttl", "5"],
        ["--context", "new", "--context-ttl", "0"],
        ["--context", "new", "--context-ttl", "86401"],
        ["--limit", "0"],
    ],
)
def test_invalid_context_requests_refused_before_launch(flags, capsys):
    assert cli.main(["go", "https://test.invalid", *flags]) == 2
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "invalid_args"


@pytest.mark.parametrize(
    "method",
    [
        "Target.getTargets",
        "Target.disposeBrowserContext",
        "Target.createTarget",
        "Page.bringToFront",
        "Browser.close",
        "Browser.setDownloadBehavior",
    ],
)
def test_lifecycle_cannot_be_dispatched_as_raw_cdp(method, capsys):
    assert cdp_cmds.cmd_browser_cdp_command(SimpleNamespace(method=method, params_json="{}")) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "managed_lifecycle_required"


def test_broken_session_is_not_implicitly_replaced():
    scope()
    claim("isolated", "C")
    with pytest.raises(ContextError, match="context_required"):
        context_route._select(SimpleNamespace(command="eval", port=PORT))
    with pytest.raises(ContextError, match="target_lease_mismatch"):
        context_route._select(SimpleNamespace(command="eval", port=PORT, tab="unknown"))
    assert context_route._select(SimpleNamespace(command="go", port=PORT, context="default")) is None
    with db.read_connection() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE context_leases SET ttl_sec=-1")


def test_missing_child_is_released_without_closing_live_siblings():
    row = scope()
    claim("kept", "C")
    claim("lost", "C", role="secondary")
    claim("public")
    db.write_session_state(f"refs:{PORT}", {"targetId": "lost", "refs": ["gone"]})
    context_store.reconcile_pages(row, {"kept"})
    assert {r["targetId"] for r in db.read_leases()["leases"]} == {"kept", "public"}
    assert context_store.require("C", PORT)["error"] == ""
    assert db.read_session_state(f"refs:{PORT}", {}) == {"contextGone": "C"}


def test_incomplete_inventory_never_disposes_live_context(monkeypatch):
    row = scope()
    client = fake_browser(monkeypatch)
    client.targets.side_effect = ContextError("context_targets_unavailable")
    with db.read_connection() as conn:
        assert context_keeper._sweep(conn, row["lease_id"], client)
    assert not context_store.require("C", PORT)["error"]
    assert not client.close.called and not client.call.called


def test_occupied_browser_refuses_restart_and_stale_row_does_not_block(monkeypatch):
    from agent_browser import bridge

    scope()
    client = fake_browser(monkeypatch)
    monkeypatch.setattr(cdp, "version", lambda p: {"Browser": "fixture"})
    monkeypatch.setattr(bridge, "_windows_extension_dir", lambda: {})
    monkeypatch.setattr(bridge, "chrome_launch_diagnostics", lambda p: {})
    monkeypatch.setattr(bridge, "extension_port_unhealthy", lambda p: False)
    monkeypatch.setattr(bridge.proxy_state, "get_proxy", lambda: None)
    monkeypatch.setattr(bridge, "launch_chrome", Mock(side_effect=AssertionError("must not restart")))
    assert bridge.ensure_bridge(PORT, force_restart=True)["error"] == "browser_has_context_leases"
    client.ids.return_value = set()
    assert not browser_context.in_use(PORT)


def test_unacknowledged_download_preserves_existing_file(monkeypatch, tmp_path):
    from contextlib import nullcontext

    from agent_browser import downloads

    client = Mock()
    monkeypatch.setattr(cdp, "page_connection", lambda *args: nullcontext(client))
    path = tmp_path / "old"
    path.write_bytes(b"unchanged")
    frame = {"frameTree": {"frame": {"id": "F", "loaderId": "L", "url": "https://test.invalid/"}}}
    resource = {"resource": {"success": True, "stream": "s", "httpStatusCode": 200, "headers": {"Content-Length": "4"}}}
    for chunks, error in [
        ([{"data": "abc", "eof": True}, {}], "download_length_mismatch"),
        ([{"data": "ab", "eof": False}, ContextError("lost")], "lost"),
        ([{"data": "", "eof": False}], "invalid_download_chunk"),
        ([{"data": "abcd", "eof": True}, ContextError("uncertain")], "uncertain"),
    ]:
        client.call.side_effect = [frame, resource, *chunks]
        out = downloads.browser_download("/local", path, target_id="private")
        assert not out["ok"] and out["error"] == error
        assert path.read_bytes() == b"unchanged" and not list(tmp_path.glob(".ab-download-*"))
    assert len([v for v in client.call.call_args_list if v.args[0] == "Network.loadNetworkResource"]) == 4


def test_tab_view_reuses_confirmed_snapshot_and_indexes_only_its_owner(monkeypatch):
    scope()
    claim("ordinary")
    claim("private", "C")
    claim("elsewhere", port=1)
    reader = Mock(wraps=targets.read_leases)
    monkeypatch.setattr(targets, "read_leases", reader)
    monkeypatch.setattr(cdp, "tabs", lambda p: pytest.fail("snapshot must not be fetched twice"))
    visible = [{"id": "ordinary", "type": "page"}, {"id": "private", "type": "service_worker"}]
    view = targets.owned_view(PORT, tabs=visible)
    reader.assert_called_once_with(owner=OWNER, port=PORT)
    assert view["owned"] == ["ordinary"]
    assert {t["targetId"] for t in view["leases"]} == {"ordinary", "private"}


def test_implicit_shared_match_cannot_resolve_an_isolated_page(monkeypatch):
    scope()
    claim("ordinary")
    claim("private", "C")
    monkeypatch.setattr(
        cdp,
        "tabs",
        lambda p: [
            {"type": "page", "id": "private", "url": "https://isolated.invalid/"},
            {"type": "page", "id": "ordinary", "url": "https://ordinary.invalid/"},
        ],
    )
    assert targets.matching_tab(PORT, "current", OWNER)["id"] == "ordinary"
    assert targets.matching_tab(PORT, "https://isolated.invalid/", OWNER) is None
    assert targets.matching_tab(PORT, "private", OWNER) is None


@pytest.mark.skipif(not hasattr(context_keeper.select, "kqueue"), reason="Darwin file notifications")
def test_keeper_wakeup_on_commit_without_polling(tmp_path):
    with (tmp_path / "context-keeper.lock").open("a+b") as lock, context_keeper._wakeups(lock.fileno()) as wait:
        assert not wait(0)
        context_store.notify_keeper()
        assert wait(0.5)
        assert not wait(0)
        row = scope()
        context_store.forget(row)
        assert wait(0.5)
