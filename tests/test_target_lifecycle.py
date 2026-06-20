"""Target lifecycle regressions: lease GC and owner-scoped reuse."""

from __future__ import annotations

from agent_browser import target_lifecycle as tl
from agent_browser.process_fingerprint import session_owner_str


def test_gc_drops_stale_named_owner_without_closing_live_tabs(monkeypatch):
    live = {"LIVE-JSH", "LIVE-PPID"}
    closed = []
    removed = []

    monkeypatch.setattr(tl, "live_tab_ids", lambda port: set(live))
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda: {
            "leases": [
                {"leaseId": "A", "targetId": "LIVE-JSH", "owner": "jsh", "ownerPpid": 0, "ownerPpidStart": 0},
                {"leaseId": "B", "targetId": "DEAD", "owner": "jsh", "ownerPpid": 0, "ownerPpidStart": 0},
                {"leaseId": "C", "targetId": "LIVE-PPID", "owner": "ppid-1@1", "ownerPpid": 1, "ownerPpidStart": 1},
            ]
        },
    )
    monkeypatch.setattr(tl, "lease_is_alive", lambda lease: False)
    monkeypatch.setattr(tl.cdp, "close_tab", lambda port, tid: closed.append(tid) or True)
    monkeypatch.setattr(tl, "remove_lease", lambda **kw: removed.append(kw) or [])
    monkeypatch.setattr(tl, "append_event", lambda *a, **k: None)
    monkeypatch.setattr(tl, "read_owned_tabs", lambda: [])
    monkeypatch.setattr(tl, "write_owned_tabs", lambda values: None)

    out = tl.gc_dead_ppid_leases(1)

    assert closed == ["LIVE-PPID"]
    assert any(item.get("target_id") == "DEAD" for item in removed if isinstance(item, dict))
    assert out["closedTabs"] == ["LIVE-PPID"]
    assert sorted(out["droppedLeases"]) == ["B", "C"]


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
        lambda: {"leases": [{"leaseId": "L1", "targetId": "A", "owner": "ppid-9@9"}]},
    )

    assert tl.matching_tab(1, "https://x.example/", owner="ppid-9@9")["id"] == "A"
    assert tl.matching_tab(1, "https://x.example/", owner="ppid-8@8") is None


def test_session_owner_suffix_for_non_default_session(monkeypatch):
    monkeypatch.setenv("AB_SESSION_ID", "chatpopup")
    assert session_owner_str().endswith("#session-chatpopup")


def test_current_ppid_lease_prefers_session_scoped_owner(monkeypatch):
    monkeypatch.setenv("AB_SESSION_ID", "chatpopup")
    owner = session_owner_str()
    plain_owner = owner.split("#session-", 1)[0]
    monkeypatch.setattr(tl, "live_tab_ids", lambda port: {"A", "B"})
    monkeypatch.setattr(
        tl,
        "read_leases",
        lambda: {
            "leases": [
                {"leaseId": "L1", "targetId": "A", "owner": plain_owner, "updatedAt": 2},
                {"leaseId": "L2", "targetId": "B", "owner": owner, "updatedAt": 1},
            ]
        },
    )
    assert tl.current_ppid_lease(1)["targetId"] == "B"
