"""Unit tests for select_tab sticky/stale-target behavior (page.py).

Regression for: screenshot/network silently using the wrong tab, and a stale
explicit --target-id dead-ending with 'tab not found' instead of falling back.
"""

from __future__ import annotations

import pytest

from agent_browser.commands import page

_TABS = [
    {"id": "STICKY", "type": "page", "url": "https://sticky.example/"},
    {"id": "OTHER", "type": "page", "url": "https://other.example/"},
    {"id": "BG", "type": "background_page", "url": "chrome-extension://x"},
]


@pytest.fixture(autouse=True)
def _stub(monkeypatch):
    monkeypatch.setattr(page.cdp, "tabs", lambda port: list(_TABS))


def _set_sticky(monkeypatch, target_id):
    monkeypatch.setattr("agent_browser.state.read_refs", lambda: {"targetId": target_id})


def test_no_target_prefers_sticky(monkeypatch):
    _set_sticky(monkeypatch, "STICKY")
    sel = page.select_tab(1, url=None, target_id=None)
    assert sel["ok"] and sel["tab"]["id"] == "STICKY"


def test_no_target_no_sticky_uses_first_page(monkeypatch):
    _set_sticky(monkeypatch, None)
    sel = page.select_tab(1, url=None, target_id=None)
    assert sel["ok"] and sel["tab"]["id"] == "STICKY"  # first PAGE tab (BG skipped)


def test_no_target_skips_non_page_tabs(monkeypatch):
    _set_sticky(monkeypatch, None)
    monkeypatch.setattr(
        page.cdp,
        "tabs",
        lambda port: [{"id": "BG", "type": "background_page"}, {"id": "P1", "type": "page", "url": "u"}],
    )
    sel = page.select_tab(1, url=None, target_id=None)
    assert sel["tab"]["id"] == "P1"


def test_valid_target_used_directly(monkeypatch):
    _set_sticky(monkeypatch, "STICKY")
    sel = page.select_tab(1, url=None, target_id="OTHER")
    assert sel["ok"] and sel["tab"]["id"] == "OTHER"
    assert not sel.get("fellBackToSticky")


def test_stale_target_falls_back_to_sticky(monkeypatch):
    _set_sticky(monkeypatch, "STICKY")
    sel = page.select_tab(1, url=None, target_id="GONE_TARGET_ID")
    assert sel["ok"] and sel["tab"]["id"] == "STICKY"
    assert sel["fellBackToSticky"] is True and sel["staleTargetId"] == "GONE_TARGET_ID"


def test_stale_target_no_sticky_falls_back_to_first(monkeypatch):
    _set_sticky(monkeypatch, None)
    sel = page.select_tab(1, url=None, target_id="GONE")
    assert sel["ok"] and sel["tab"]["id"] == "STICKY"  # first page tab
    assert sel["fellBackToSticky"] is True


def test_no_page_tabs_fails_cleanly(monkeypatch):
    monkeypatch.setattr(page.cdp, "tabs", lambda port: [])
    _set_sticky(monkeypatch, None)
    sel = page.select_tab(1, url=None, target_id=None)
    assert not sel["ok"] and sel["error"] == "tab_no_match"
