"""Sensitive-host click policy tests (bridge mocked)."""
from __future__ import annotations

import json

import pytest

from agent_browser import web_facade as wf


def test_sensitive_host_detection():
    assert wf._is_sensitive("https://demo.binance.com/en/trade/BTC_USDT")
    assert wf._is_sensitive("https://accounts.binance.com/en/login")
    assert not wf._is_sensitive("https://example.com/")
    assert not wf._is_sensitive("")


class Args:
    def __init__(self, **kw):
        self.web_command = kw.get("web_command")
        self.text = kw.get("text", "")
        self.tag = kw.get("tag")
        self.trusted = kw.get("trusted", False)
        self.match = kw.get("match")
        self.value = kw.get("value")
        self.url = kw.get("url")
        self.chars = kw.get("chars", 2000)
        self.expression = kw.get("expression", "")
        self.out = kw.get("out")


def run_click(monkeypatch, url, text, trusted=False, dom_found=True):
    """Drive cmd_web click with a mocked bridge and a stored tab."""
    state = {"tabId": 7}
    monkeypatch.setattr(wf, "_state_load", lambda: state)

    def fake_profile():
        return {"ok": True, "id": "pid", "name": "Chrome"}

    monkeypatch.setattr(wf, "_profile", fake_profile)

    def fake_bridge(tool, args, timeout=90):
        if tool == "browser_tabs":
            return {"structuredContent": {"tabs": [{"id": 7, "url": url}]}}
        if tool == "browser_snapshot":
            return {"structuredContent": {"elements": [
                {"tag": "button", "name": text, "ref": "r1"}]}}
        if tool == "browser_evaluate":
            # the real bridge returns the page's JSON string as `value`
            return {"structuredContent": {"value": json.dumps({"found": dom_found, "tag": "button"})}}
        return {"structuredContent": {}}

    monkeypatch.setattr(wf, "_bridge", fake_bridge)

    import argparse

    ns = argparse.Namespace()
    ns.__dict__.update(Args(web_command="click", text=text, trusted=trusted).__dict__)
    emitted = {}
    monkeypatch.setattr(wf, "emit", lambda payload, **kw: (emitted.update(payload), 0)[1])
    wf.cmd_web(ns)
    return emitted


def test_sensitive_host_uses_dom_click(monkeypatch):
    out = run_click(monkeypatch, "https://demo.binance.com/en/x", "Create API")
    assert out["ok"] is True and out["data"]["mode"] == "dom"


def test_sensitive_host_missing_element_reports_without_debugger(monkeypatch):
    out = run_click(monkeypatch, "https://www.binance.com/en/x", "Nope", dom_found=False)
    assert out["ok"] is False and out["data"]["failure"]["mode"] == "dom"


def test_nonsensitive_host_still_trusted_channel(monkeypatch):
    out = run_click(monkeypatch, "https://example.com/", "Go")
    assert out["ok"] is True and out["data"]["mode"] == "trusted"
