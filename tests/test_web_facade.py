"""Unit tests for the web facade retry/finder logic (bridge mocked)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_browser import web_facade as wf


class FakeBridge:
    def __init__(self, script):
        self.script = script
        self.calls = []

    def __call__(self, tool, args, timeout=90):
        self.calls.append((tool, json.dumps(args, sort_keys=True)[:120]))
        step = self.script.pop(0) if self.script else {"isError": True, "code": "dead"}
        return step


def test_profile_picks_connected(monkeypatch):
    fb = FakeBridge([{"structuredContent": {"profiles": [
        {"id": "paused-one", "connected": True, "paused": True},
        {"id": "live-one", "connected": True, "paused": False, "name": "Chrome"},
    ]}}])
    monkeypatch.setattr(wf, "_bridge", fb)
    p = wf._profile()
    assert p["ok"] and p["id"] == "live-one"


def test_op_retries_on_url_change(monkeypatch):
    # first attempt URL_CHANGED, second succeeds with refreshed expectedUrl
    calls = []

    def fake_bridge(tool, args, timeout=90):
        calls.append((tool, args))
        if tool == "browser_tabs":
            return {"structuredContent": {"tabs": [{"id": 7, "url": "https://x.example/b"}]}}
        if len([c for c in calls if c[0] == "browser_evaluate"]) == 1:
            return {"isError": True, "code": "URL_CHANGED"}
        return {"structuredContent": {"ok": True}}

    monkeypatch.setattr(wf, "_bridge", fake_bridge)
    d = wf._op("pid", 7, "browser_evaluate", {"expression": "1"})
    assert not d.get("isError")
    sent = [a for t, a in calls if t == "browser_evaluate"]
    assert sent[0]["expectedUrl"] == "https://x.example/b"


def test_find_matches_name_or_placeholder():
    els = [
        {"tag": "button", "name": "Create API"},
        {"tag": "input", "name": "Label API Key to proceed"},
    ]
    assert wf._find(els, "create api", "button")["name"] == "Create API"
    assert wf._find(els, "label api", "input")["tag"] == "input"
    assert wf._find(els, "nope", "button") is None


def test_bridge_missing_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(wf, "BRIDGE_CLI", tmp_path / "nope.py")
    d = wf._bridge("browser_tabs", {})
    assert d.get("isError") and d["code"] == "bridge_missing"


def test_state_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(wf, "STATE_FILE", tmp_path / "web.json")
    wf._state_save({"tabId": 42})
    assert wf._state_load() == {"tabId": 42}
