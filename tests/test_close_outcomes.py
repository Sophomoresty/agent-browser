from __future__ import annotations

import argparse
import json
from contextlib import nullcontext

import pytest

from agent_browser import cdp, state, state_db
from agent_browser import target_lifecycle as tl
from agent_browser.commands import tabs


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(state_db, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_db, "STATE_DB_FILE", tmp_path / "test.sqlite")
    monkeypatch.setattr(state_db, "SESSION_ID", "a")
    monkeypatch.setenv("AB_SESSION_ID", "a")
    monkeypatch.setattr(cdp.urllib.request, "urlopen", lambda *a, **k: pytest.fail("offline test"))


def claim(tid, sid="a", port=1, lease_id=None):
    state.upsert_lease(
        {
            "leaseId": lease_id or "lease-" + tid,
            "targetId": tid,
            "owner": "session-" + sid,
            "sessionId": sid,
            "port": port,
            "ttlSec": 1,
            "updatedAt": 1,
        }
    )
    state.add_owned_tabs([tid], sid)


def leased():
    return {row["targetId"]: row["leaseId"] for row in state.read_leases()["leases"]}


@pytest.mark.parametrize("response", [None, {}, [{}], [{"id": "A", "type": "page"}]])
def test_close_ack_alone_is_insufficient(monkeypatch, response):
    monkeypatch.setattr(cdp.urllib.request, "urlopen", lambda *a, **k: nullcontext())
    monkeypatch.setattr(cdp, "http_json", lambda *a, **k: response)
    monkeypatch.setattr(cdp.time, "sleep", lambda _: None)
    assert cdp.close_tab(1, "A") is False


def test_close_waits_for_disappearance(monkeypatch):
    snapshots = iter([[{"id": "A"}], [{"id": "B"}]])
    monkeypatch.setattr(cdp.urllib.request, "urlopen", lambda *a, **k: nullcontext())
    monkeypatch.setattr(cdp, "http_json", lambda *a, **k: next(snapshots))
    assert cdp.close_tab(1, "A")


def test_mismatched_lease_never_sends_close():
    claim("A")
    result = tl.release_target(target_id="A", lease_id="stale", owner="session-a", port=1, close=True)
    assert result["error"] == "target_lease_not_found"
    assert set(leased()) == {"A"}


def test_filtered_leases_match_all_conditions():
    claim("A")
    claim("B", "b")
    claim("C", "a", 2)
    assert [row["targetId"] for row in state.read_leases(owner="session-a", port=1)["leases"]] == ["A"]
    assert state.read_leases(owner="session-b", target_id="C")["leases"] == []
    assert len(state.read_leases()["leases"]) == 3


def test_close_failure_preserves_lease_and_retry_clears_only_its_refs(monkeypatch, capsys):
    claim("A")
    claim("OTHER", "b")
    state.write_refs({"targetId": "A"}, port=1)
    state.write_refs({"targetId": "B"}, port=2)
    args = argparse.Namespace(target_id="A", port=1)
    monkeypatch.setattr(cdp, "close_tab", lambda port, tid: False)
    assert tabs.cmd_close_tab(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is result["data"]["ok"] is False
    assert set(leased()) == {"A", "OTHER"}
    assert state.read_owned_tabs("a") == ["A"]
    assert state.read_refs(port=1)["targetId"] == "A"
    monkeypatch.setattr(cdp, "close_tab", lambda port, tid: True)
    assert tabs.cmd_close_tab(args) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert state.read_refs(port=1) == {}
    assert state.read_refs(port=2)["targetId"] == "B"
    assert state.read_owned_tabs("a") == []
    assert state.read_owned_tabs("b") == ["OTHER"]
    assert set(leased()) == {"OTHER"}


def test_replacement_lease_is_not_released(monkeypatch, capsys):
    claim("A")

    def replace(port, tid):
        claim(tid, lease_id="replacement")
        return True

    monkeypatch.setattr(cdp, "close_tab", replace)
    assert tabs.cmd_close_tab(argparse.Namespace(target_id="A", port=1)) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["failure"]["error_class"] == "target_lease_changed"
    assert result["data"]["ok"] is False
    assert leased() == {"A": "replacement"}


def test_gc_unreachable_is_not_a_confirmed_empty_list(monkeypatch):
    claim("A")
    claim("B", "b")

    def offline(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(cdp, "http_json", offline)
    result = tl.gc_orphan_leases(1, owner="session-a")
    assert result["error"] == "tab_list_unavailable"
    assert set(leased()) == {"A", "B"}
    monkeypatch.setattr(cdp, "http_json", lambda *args, **kwargs: [])
    assert tl.gc_orphan_leases(1, owner="session-a")["droppedLeases"] == ["lease-A"]
    assert set(leased()) == {"B"}
    assert state.read_owned_tabs("a") == []


def test_failed_gc_preserves_expired_lease_through_startup(monkeypatch):
    claim("A")
    monkeypatch.setattr(cdp, "tab_snapshot", lambda port: [{"id": "A"}])
    monkeypatch.setattr(tl, "session_owner_str", lambda: "session-a")
    monkeypatch.setattr(cdp, "close_tab", lambda port, tid: False)
    result = tl.gc_orphan_leases(1)
    assert result["droppedLeases"] == [] and result["failedTargets"] == ["A"]
    tl.prune_owned_tabs(1)
    assert set(leased()) == {"A"}


def test_destroy_partial_failure_can_resume(monkeypatch, capsys):
    claim("A")
    claim("B", port=2)
    claim("OTHER", "b")
    args = argparse.Namespace(session_command="destroy", name="a", force=True)
    monkeypatch.setattr(cdp, "close_tab", lambda port, tid: (port, tid) == (1, "A"))
    assert tabs.cmd_session(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["closedTabs"] == ["A"]
    assert result["data"]["leasesRemoved"] == 1
    assert result["data"]["failedTargets"][0]["targetId"] == "B"
    assert set(leased()) == {"B", "OTHER"}
    assert state.read_owned_tabs("a") == ["B"]
    monkeypatch.setattr(cdp, "close_tab", lambda port, tid: (port, tid) == (2, "B"))
    assert tabs.cmd_session(args) == 0
    assert set(leased()) == {"OTHER"}
    assert {row["session_id"] for row in state.list_sessions()} == {"b"}


def test_destroy_preserves_concurrent_tab(monkeypatch, capsys):
    claim("A")

    def new_claim(port, tid):
        claim("B")
        return True

    monkeypatch.setattr(cdp, "close_tab", new_claim)
    assert tabs.cmd_session(argparse.Namespace(session_command="destroy", name="a", force=True)) == 1
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "session_changed"
    assert set(leased()) == {"B"}
    assert state.read_owned_tabs("a") == ["B"]
