"""Target lifecycle regressions: lease GC and owner-scoped reuse."""

from __future__ import annotations

import pytest

from agent_browser import target_lifecycle as tl
from agent_browser.process_fingerprint import session_owner_str


def test_current_session_lease_prefers_most_recent_secondary(monkeypatch):
    monkeypatch.setattr(tl, "session_owner_str", lambda: "session-agent-a")
    monkeypatch.setattr(tl, "live_tab_ids", lambda port: {"PRIMARY", "SECONDARY"})
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {
                    "leaseId": "LP",
                    "targetId": "PRIMARY",
                    "owner": "session-agent-a",
                    "port": 1,
                    "role": "primary",
                    "updatedAt": 10,
                },
                {
                    "leaseId": "LS",
                    "targetId": "SECONDARY",
                    "owner": "session-agent-a",
                    "port": 1,
                    "role": "secondary",
                    "updatedAt": 20,
                },
            ]
        },
    )

    assert tl.current_session_lease(1)["targetId"] == "SECONDARY"
    assert tl.current_session_lease(1, role="primary")["targetId"] == "PRIMARY"


def test_gc_owner_scope_does_not_close_foreign_expired_tab(monkeypatch):
    closed = []
    monkeypatch.setattr(tl.cdp, "tab_snapshot", lambda port: [{"id": "OWN"}, {"id": "FOREIGN"}])
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {"leaseId": "O", "targetId": "OWN", "owner": "session-a", "port": 1, "updatedAt": 100, "ttlSec": 100},
                {"leaseId": "F", "targetId": "FOREIGN", "owner": "session-b", "port": 1, "updatedAt": 1, "ttlSec": 1},
            ]
        },
    )
    monkeypatch.setattr(tl, "now_ts", lambda: 200)
    monkeypatch.setattr(tl.cdp, "close_tab", lambda port, target_id: closed.append(target_id) or True)
    monkeypatch.setattr(tl, "remove_lease", lambda **kwargs: [])
    monkeypatch.setattr(tl, "read_owned_tabs", lambda session_id=None: [])
    monkeypatch.setattr(tl, "write_owned_tabs", lambda values, session_id=None: None)

    result = tl.gc_orphan_leases(1, owner="session-a")

    assert result["closedTabs"] == []
    assert closed == []


def test_resolve_target_fails_at_per_session_cap_without_opening(monkeypatch):
    monkeypatch.setattr(tl, "sync_owned_state", lambda port, owner=None: [f"T{i}" for i in range(8)])
    monkeypatch.setattr(tl, "matching_tab", lambda *args, **kwargs: None)
    monkeypatch.setattr(tl.cdp, "new_tab", lambda *args, **kwargs: pytest.fail("must fail before opening a tab"))

    result = tl.resolve_target(
        target="https://example.test",
        port=1,
        open_policy="new",
        owner="session-agent-a",
    )

    assert result["ok"] is False
    assert result["error"] == "tab_capacity_exhausted"
    assert result["ownedCount"] == 8


def test_gc_orphan_leases_drops_dead_tab_leases(monkeypatch):
    """Leases pointing at nonexistent tabs should be dropped (no tab close)."""
    live = {"LIVE-A", "LIVE-B"}
    removed = []

    monkeypatch.setattr(tl.cdp, "tab_snapshot", lambda port: [{"id": tid} for tid in live])
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {
                    "leaseId": "A",
                    "targetId": "LIVE-A",
                    "owner": "session-alpha",
                    "port": 1,
                    "sessionDir": "/tmp/exists",
                    "protected": True,
                    "updatedAt": 1,
                },
                {
                    "leaseId": "B",
                    "targetId": "DEAD",
                    "owner": "session-alpha",
                    "port": 1,
                    "sessionDir": "/tmp/exists",
                    "protected": False,
                    "updatedAt": 1,
                },
            ]
        },
    )
    monkeypatch.setattr(tl, "remove_lease", lambda **kw: removed.append(kw) or [])
    monkeypatch.setattr(tl, "append_event", lambda *a, **k: None)
    monkeypatch.setattr(tl, "read_owned_tabs", lambda session_id=None: [])
    monkeypatch.setattr(tl, "write_owned_tabs", lambda values, session_id=None: None)

    out = tl.gc_orphan_leases(1)

    assert out["closedTabs"] == []
    assert any(item.get("target_id") == "DEAD" for item in removed if isinstance(item, dict))


def test_gc_orphan_leases_closes_tab_when_session_dir_missing(monkeypatch, tmp_path):
    """Unprotected tab whose session dir is gone and idle > TTL should be closed."""
    live = {"ORPHAN-TAB"}
    closed = []
    removed = []
    missing_dir = str(tmp_path / "no-such-session")

    monkeypatch.setattr(tl.cdp, "tab_snapshot", lambda port: [{"id": tid} for tid in live])
    monkeypatch.setattr(tl, "AB_SESSION_LEASE_TTL", 60)
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {
                    "leaseId": "X",
                    "targetId": "ORPHAN-TAB",
                    "owner": "session-dead",
                    "port": 1,
                    "sessionDir": missing_dir,
                    "protected": False,
                    "updatedAt": 1,
                }
            ]
        },
    )
    monkeypatch.setattr(tl.cdp, "close_tab", lambda port, tid: closed.append(tid) or True)
    monkeypatch.setattr(tl, "remove_lease", lambda **kw: removed.append(kw) or [])
    monkeypatch.setattr(tl, "append_event", lambda *a, **k: None)
    monkeypatch.setattr(tl, "read_owned_tabs", lambda session_id=None: [])
    monkeypatch.setattr(tl, "write_owned_tabs", lambda values, session_id=None: None)
    monkeypatch.setattr(tl, "now_ts", lambda: 1000)

    out = tl.gc_orphan_leases(1)

    assert closed == ["ORPHAN-TAB"]
    assert out["closedTabs"] == ["ORPHAN-TAB"]


def test_gc_orphan_leases_keeps_protected_tabs_even_without_session_dir(monkeypatch, tmp_path):
    """Protected tabs must never be closed by orphan GC."""
    live = {"PROTECTED-TAB"}
    closed = []
    missing_dir = str(tmp_path / "gone")

    monkeypatch.setattr(tl.cdp, "tab_snapshot", lambda port: [{"id": tid} for tid in live])
    monkeypatch.setattr(tl, "AB_SESSION_LEASE_TTL", 60)
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {
                    "leaseId": "P",
                    "targetId": "PROTECTED-TAB",
                    "owner": "session-old",
                    "port": 1,
                    "sessionDir": missing_dir,
                    "protected": True,
                    "updatedAt": 1,
                }
            ]
        },
    )
    monkeypatch.setattr(tl.cdp, "close_tab", lambda port, tid: closed.append(tid) or True)
    monkeypatch.setattr(tl, "remove_lease", lambda **kw: [])
    monkeypatch.setattr(tl, "append_event", lambda *a, **k: None)
    monkeypatch.setattr(tl, "read_owned_tabs", lambda: [])
    monkeypatch.setattr(tl, "write_owned_tabs", lambda values: None)
    monkeypatch.setattr(tl, "now_ts", lambda: 1000)

    out = tl.gc_orphan_leases(1)

    assert closed == []
    assert out["closedTabs"] == []


def test_matching_tab_owner_filters_to_owned_live_tabs(monkeypatch):
    monkeypatch.setattr(
        tl,
        "page_tabs",
        lambda port: [
            {"id": "A", "type": "page", "url": "https://x.example/"},
            {"id": "B", "type": "page", "url": "https://x.example/"},
        ],
    )
    monkeypatch.setattr(tl, "live_tab_ids", lambda port: {"A", "B"})
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {"leases": [{"leaseId": "L1", "targetId": "A", "owner": "session-alpha", "port": 1}]},
    )

    assert tl.matching_tab(1, "https://x.example/", owner="session-alpha")["id"] == "A"
    assert tl.matching_tab(1, "https://x.example/", owner="session-beta") is None


def test_session_owner_is_session_based(monkeypatch):
    monkeypatch.setenv("AB_SESSION_ID", "chatpopup")
    assert session_owner_str() == "session-chatpopup"


def test_current_session_lease_picks_matching_session(monkeypatch):
    monkeypatch.setenv("AB_SESSION_ID", "chatpopup")
    owner = session_owner_str()
    monkeypatch.setattr(tl, "live_tab_ids", lambda port: {"A", "B"})
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {"leaseId": "L1", "targetId": "A", "owner": "session-default", "port": 1, "updatedAt": 2},
                {"leaseId": "L2", "targetId": "B", "owner": owner, "port": 1, "updatedAt": 1},
            ]
        },
    )
    assert tl.current_session_lease(1)["targetId"] == "B"


def test_eviction_preserves_one_tab_per_session(monkeypatch):
    """Session-aware eviction must keep at least one tab per session."""
    monkeypatch.setattr(tl, "live_tab_ids", lambda port: {"A1", "A2", "B1"})
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {"leaseId": "L1", "targetId": "A1", "owner": "session-alpha", "updatedAt": 1, "protected": False},
                {"leaseId": "L2", "targetId": "A2", "owner": "session-alpha", "updatedAt": 5, "protected": False},
                {"leaseId": "L3", "targetId": "B1", "owner": "session-beta", "updatedAt": 2, "protected": False},
            ]
        },
    )
    candidates = tl._pick_eviction_candidates(["A1", "A2", "B1"], set(), 2)
    assert "A1" in candidates
    assert "B1" not in candidates
    assert "A2" not in candidates


def test_eviction_emits_cap_pressure_when_only_one_per_session(monkeypatch):
    """Primary-only capacity pressure must fail closed without evicting a session."""
    events = []
    monkeypatch.setattr(tl, "live_tab_ids", lambda port: {"A1", "B1", "C1"})
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda **filters: {
            "leases": [
                {
                    "leaseId": "L1",
                    "targetId": "A1",
                    "owner": "session-a",
                    "role": "primary",
                    "updatedAt": 1,
                    "protected": False,
                },
                {
                    "leaseId": "L2",
                    "targetId": "B1",
                    "owner": "session-b",
                    "role": "primary",
                    "updatedAt": 2,
                    "protected": False,
                },
                {
                    "leaseId": "L3",
                    "targetId": "C1",
                    "owner": "session-c",
                    "role": "primary",
                    "updatedAt": 3,
                    "protected": False,
                },
            ]
        },
    )
    monkeypatch.setattr(tl, "append_event", lambda kind, payload=None: events.append(kind))
    candidates = tl._pick_eviction_candidates(["A1", "B1", "C1"], set(), 2)
    assert candidates == []
    assert "tab.cap_pressure" in events
