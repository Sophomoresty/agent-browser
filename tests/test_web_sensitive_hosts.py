"""Legacy click channels never fall through to a second click."""

from __future__ import annotations

from agent_browser import web_facade as wf


def test_sensitive_host_detection():
    assert wf._is_sensitive("https://demo.binance.com/en/")
    assert wf._is_sensitive("https://accounts.binance.com/en/login")
    assert not wf._is_sensitive("https://example.com/?next=binance.com")
    assert not wf._is_sensitive("")


def test_sensitive_host_uses_dom_click(user_browser):
    user_browser.acquire("https://demo.binance.com/en/x")
    out = user_browser.run("web", "click", "Go")
    assert out["data"]["mode"] == "dom"
    assert user_browser.count("click") == 0 and user_browser.count("evaluate") == 1


def test_sensitive_host_missing_element_reports_without_debugger(user_browser):
    url = "https://www.binance.com/en/x"
    user_browser.acquire(url)
    user_browser.replies["evaluate"] = {
        "structuredContent": {"tab": {"id": 7, "url": url}, "expectedUrl": url, "value": False}
    }
    out = user_browser.run("web", "click", "Nope", code=1)
    assert out["data"]["mode"] == "dom"
    assert user_browser.count("click") == 0


def test_nonsensitive_host_still_trusted_channel(user_browser):
    user_browser.acquire()
    out = user_browser.run("web", "click", "Go")
    assert out["ok"] is True and out["data"]["mode"] == "trusted"
    assert user_browser.count("click") == 1 and user_browser.count("evaluate") == 0
