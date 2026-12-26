"""Unit tests for instance-gc and label --tab pinning."""

from __future__ import annotations

import pytest

from agent_browser import instances
from agent_browser.label_route import resolve_label_tab


class TestInstanceGc:
    def _patch_list(self, monkeypatch, rows):
        monkeypatch.setattr(instances, "instance_list", lambda: {"ok": True, "instances": rows})

    def test_stops_idle_instance(self, monkeypatch):
        self._patch_list(
            monkeypatch,
            [
                {
                    "name": "old",
                    "port": 19231,
                    "alive": True,
                    "idleSec": 3 * 3600,
                }
            ],
        )
        stopped = {}

        def fake_down(name):
            stopped[name] = True
            return {"ok": True, "name": name}

        monkeypatch.setattr(instances, "instance_down", fake_down)
        out = instances.instance_gc(idle_minutes=120.0)
        assert out["ok"] and stopped == {"old": True}
        assert out["stopped"][0]["reason"] == "stopped"

    def test_keeps_active_instance(self, monkeypatch):
        self._patch_list(
            monkeypatch,
            [
                {
                    "name": "busy",
                    "port": 19231,
                    "alive": True,
                    "idleSec": 60,
                }
            ],
        )
        monkeypatch.setattr(instances, "instance_down", lambda name: pytest.fail("must not stop"))
        out = instances.instance_gc(idle_minutes=120.0)
        assert out["stopped"] == [] and out["kept"][0]["reason"] == "active"

    def test_exclude_protects_by_name(self, monkeypatch):
        self._patch_list(
            monkeypatch,
            [
                {
                    "name": "keepme",
                    "port": 19231,
                    "alive": True,
                    "idleSec": 99999,
                }
            ],
        )
        monkeypatch.setattr(instances, "instance_down", lambda name: pytest.fail("must not stop"))
        out = instances.instance_gc(idle_minutes=1.0, exclude={"keepme"})
        assert out["kept"][0]["reason"] == "excluded"

    def test_dry_run_does_not_stop(self, monkeypatch):
        self._patch_list(
            monkeypatch,
            [
                {
                    "name": "old",
                    "port": 19231,
                    "alive": True,
                    "idleSec": 99999,
                }
            ],
        )
        monkeypatch.setattr(instances, "instance_down", lambda name: pytest.fail("must not stop"))
        out = instances.instance_gc(idle_minutes=1.0, dry_run=True)
        assert out["stopped"][0]["reason"] == "would-stop"

    def test_dead_entries_ignored(self, monkeypatch):
        self._patch_list(
            monkeypatch,
            [
                {
                    "name": "dead",
                    "port": 19231,
                    "alive": False,
                    "idleSec": 99999,
                }
            ],
        )
        monkeypatch.setattr(instances, "instance_down", lambda name: pytest.fail("must not stop"))
        out = instances.instance_gc(idle_minutes=1.0)
        assert out["stopped"] == [] and out["kept"] == []

    def test_parse_iso_utc_roundtrip(self):
        assert instances._parse_iso_utc("2026-11-10T12:00:00Z") == pytest.approx(
            instances._parse_iso_utc("2026-11-10T12:00:00+00:00")
        )


def _sessions(payload):
    return payload


class TestLabelTabPin:
    def _mock(self, monkeypatch, sessions):
        monkeypatch.setattr(
            "agent_browser.label_route._get_sessions",
            lambda port: {"ok": True, "sessions": sessions},
        )
        monkeypatch.setattr(
            "agent_browser.label_route.label_tabs",
            lambda label, port: {"ok": True, "result": sessions},
        )

    def test_pin_overrides_active_guess(self, monkeypatch):
        self._mock(
            monkeypatch,
            [
                {"id": "100", "label": "son", "url": "https://a.example/1", "title": "A"},
                {"id": "200", "label": "son", "url": "https://b.example/2", "title": "B"},
            ],
        )
        out = resolve_label_tab("son", prefer_tab="100")
        assert out["ok"] and out["pinned"] and out["tab"]["id"] == "100"

    def test_without_pin_rejects_ambiguous_tabs(self, monkeypatch):
        self._mock(
            monkeypatch,
            [
                {"id": "100", "label": "son", "url": "https://a.example/1", "title": "A"},
                {"id": "200", "label": "son", "url": "https://b.example/2", "title": "B"},
            ],
        )
        out = resolve_label_tab("son")
        assert not out["ok"] and out["error"] == "tab_required"
        assert out["available_ids"] == ["100", "200"]

    def test_unknown_pin_reports_available_ids(self, monkeypatch):
        self._mock(
            monkeypatch,
            [
                {"id": "100", "label": "son", "url": "https://a.example/1", "title": "A"},
            ],
        )
        out = resolve_label_tab("son", prefer_tab="999")
        assert not out["ok"] and out["available_ids"] == ["100"]
