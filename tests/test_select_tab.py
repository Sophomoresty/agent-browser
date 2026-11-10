"""Selection must never fall through to another session's page tab."""

from __future__ import annotations

import pytest

from agent_browser.commands import page

_TABS = [
    {"id": "STICKY", "type": "page", "url": "https://sticky.example/"},
    {"id": "OTHER", "type": "page", "url": "https://other.example/"},
    {"id": "BG", "type": "background_page", "url": "chrome-extension://x"}]


@pytest.fixture(autouse=True)
def _stub(monkeypatch):
    monkeypatch.setattr(page.cdp, "tabs", lambda port: list(_TABS))
    monkeypatch.setattr(
        page,
        "target_ownership",
        lambda target_id, owner, port=None: {
            "ok": target_id in {"STICKY", "OTHER"},
            "error": "target_owned_by_other_session",
            "lease": {"leaseId": f"L-{target_id}", "targetId": target_id},
        },
    )
    monkeypatch.setattr(
        "agent_browser.target_lifecycle.current_session_lease",
        lambda port: {"leaseId": "L-STICKY", "targetId": "STICKY", "role": "primary"},
    )


def _set_sticky(monkeypatch, target_id):
    monkeypatch.setattr("agent_browser.state.read_refs", lambda **k: {"targetId": target_id})


def test_no_target_prefers_owned_sticky(monkeypatch):
    _set_sticky(monkeypatch, "STICKY")
    selected = page.select_tab(1, url=None, target_id=None)
    assert selected["ok"] and selected["tab"]["id"] == "STICKY"


def test_no_sticky_uses_session_primary_not_first_global_page(monkeypatch):
    _set_sticky(monkeypatch, None)
    selected = page.select_tab(1, url=None, target_id=None)
    assert selected["ok"] and selected["tab"]["id"] == "STICKY"


def test_valid_owned_target_used_directly(monkeypatch):
    _set_sticky(monkeypatch, "STICKY")
    selected = page.select_tab(1, url=None, target_id="OTHER")
    assert selected["ok"] and selected["tab"]["id"] == "OTHER"


def test_explicit_foreign_target_fails(monkeypatch):
    _set_sticky(monkeypatch, "STICKY")
    selected = page.select_tab(1, url=None, target_id="FOREIGN")
    assert selected["ok"] is False
    assert selected["error"] == "target_owned_by_other_session"


def test_stale_explicit_target_does_not_fall_back(monkeypatch):
    _set_sticky(monkeypatch, "STICKY")
    monkeypatch.setattr(
        page,
        "target_ownership",
        lambda target_id, owner, port=None: {"ok": True, "lease": {"leaseId": "L-GONE", "targetId": target_id}},
    )
    selected = page.select_tab(1, url=None, target_id="GONE")
    assert selected["ok"] is False
    assert selected["error"] == "tab_no_match"


def test_no_owned_live_page_fails_cleanly(monkeypatch):
    monkeypatch.setattr(page.cdp, "tabs", lambda port: [])
    _set_sticky(monkeypatch, None)
    selected = page.select_tab(1, url=None, target_id=None)
    assert selected["ok"] is False
    assert selected["error"] == "session_has_no_tab_lease"
