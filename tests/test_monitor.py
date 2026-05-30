"""Phase 3 change-monitor tests: start/diff wrappers, empty-change honesty, and
the agent-facing report formatting. CDP node calls are stubbed."""

from __future__ import annotations

import json

from agent_browser import monitor


def _stub_eval(monkeypatch, value, ok=True):
    monkeypatch.setattr(monitor, "_eval", lambda port, tid, expr, timeout: {"ok": ok, "value": value})


# --------------------------------------------------------------------------- start/diff


def test_start_monitor_true_on_success(monkeypatch):
    _stub_eval(monkeypatch, True)
    assert monitor.start_monitor(1, "T1") is True


def test_start_monitor_false_on_eval_failure(monkeypatch):
    monkeypatch.setattr(monitor, "_eval", lambda *a, **k: {"ok": False, "error": "x"})
    assert monitor.start_monitor(1, "T1") is False


def test_diff_parses_change_report(monkeypatch):
    report = {
        "ok": True,
        "added": [{"tag": "span", "text": "APPEARED"}],
        "removed": [],
        "modified": [],
        "transients": ["loading..."],
        "counts": {"added": 1, "removed": 0, "modified": 0, "transients": 1},
    }
    _stub_eval(monkeypatch, json.dumps(report))
    r = monitor.diff_monitor(1, "T1")
    assert r["ok"] is True and r["counts"]["added"] == 1
    assert r["added"][0]["text"] == "APPEARED"


def test_diff_honest_failure_when_monitor_missing(monkeypatch):
    _stub_eval(monkeypatch, json.dumps({"ok": False, "error": "monitor_missing"}))
    r = monitor.diff_monitor(1, "T1")
    assert r["ok"] is False and r["error"] == "monitor_missing"


def test_diff_handles_non_string(monkeypatch):
    _stub_eval(monkeypatch, {"not": "a string"})
    r = monitor.diff_monitor(1, "T1")
    assert r["ok"] is False and "non-string" in r["error"]


def test_diff_propagates_eval_error(monkeypatch):
    monkeypatch.setattr(monitor, "_eval", lambda *a, **k: {"ok": False, "error": "tab_not_found"})
    r = monitor.diff_monitor(1, "T1")
    assert r["ok"] is False and r["error"] == "tab_not_found"


# --------------------------------------------------------------------------- is_empty_change


def test_is_empty_change_true_for_no_counts():
    assert monitor.is_empty_change({"ok": True, "counts": {"added": 0, "removed": 0, "modified": 0, "transients": 0}}) is True


def test_is_empty_change_true_for_failed_report():
    assert monitor.is_empty_change({"ok": False}) is True
    assert monitor.is_empty_change(None) is True


def test_is_empty_change_false_when_added():
    assert monitor.is_empty_change({"ok": True, "counts": {"added": 2, "removed": 0, "modified": 0, "transients": 0}}) is False


# --------------------------------------------------------------------------- format_changes_report


def test_format_report_none_for_empty():
    assert monitor.format_changes_report({"ok": True, "counts": {"added": 0, "removed": 0, "modified": 0, "transients": 0}}) == "changes: none"


def test_format_report_summarizes_counts_and_samples():
    report = {
        "ok": True,
        "added": [{"tag": "div", "text": "New item"}],
        "removed": [],
        "modified": [],
        "transients": ["saved"],
        "counts": {"added": 1, "removed": 0, "modified": 0, "transients": 1},
    }
    out = monitor.format_changes_report(report)
    assert "+1" in out and "transient: 1" in out and "New item" in out


def test_format_report_empty_string_for_failed():
    assert monitor.format_changes_report({"ok": False}) == ""


# --------------------------------------------------------------------------- inject asset


def test_monitor_js_present_and_self_contained():
    js = monitor._load_monitor_js()
    assert "window.__ab_mon" in js
    assert "start" in js and "diff" in js
    assert "transient" in js.lower()
