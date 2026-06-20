"""Facade go regressions: navigation honesty and shared do execution."""

from __future__ import annotations

import argparse

from agent_browser import facade_go
from agent_browser.parser import build_parser


def test_navigation_check_flags_chrome_error(monkeypatch):
    monkeypatch.setattr(
        facade_go.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {
                    "result": {
                        "value": {
                            "url": "chrome-error://chromewebdata/",
                            "title": "",
                            "readyState": "complete",
                            "responseStatus": None,
                            "navType": "navigate",
                        }
                    }
                }
            },
        },
    )
    r = facade_go._navigation_check(1, "T1", expected_url="https://x.example/")
    assert r["ok"] is False and r["error"] == "chrome_error_page"


def test_navigation_check_flags_http_status(monkeypatch):
    monkeypatch.setattr(
        facade_go.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {
                    "result": {
                        "value": {
                            "url": "https://x.example/",
                            "title": "",
                            "readyState": "complete",
                            "responseStatus": 404,
                            "navType": "navigate",
                        }
                    }
                }
            },
        },
    )
    r = facade_go._navigation_check(1, "T1", expected_url="https://x.example/")
    assert r["ok"] is False and r["error"] == "http_404"


def test_navigation_check_flags_host_mismatch(monkeypatch):
    monkeypatch.setattr(
        facade_go.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {
                    "result": {
                        "value": {
                            "url": "https://wall.smaad.net/wall/590841882?u=463088",
                            "title": "サービスを利用してポイントGET",
                            "readyState": "complete",
                            "responseStatus": 200,
                            "navType": "navigate",
                        }
                    }
                }
            },
        },
    )
    r = facade_go._navigation_check(1, "T1", expected_url="https://good.example/")
    assert r["ok"] is False and r["error"] == "url_host_mismatch"


def test_navigation_check_allows_sanctioned_cross_domain_redirect(monkeypatch):
    monkeypatch.setattr(
        facade_go.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {
                    "result": {
                        "value": {
                            "url": "https://wall.smaad.net/wall/590841882?u=463088",
                            "title": "サービスを利用してポイントGET",
                            "readyState": "complete",
                            "responseStatus": 200,
                            "navType": "navigate",
                        }
                    }
                }
            },
        },
    )
    r = facade_go._navigation_check(
        1,
        "T1",
        expected_url="https://wallet.alphapolis.co.jp/reward/login/1?source=https://www.alphapolis.co.jp/mypage/wallet/get",
        allowed_hosts={"wall.smaad.net"},
    )
    assert r["ok"] is True and r["details"]["redirected"] is True


def test_execute_do_dispatch_uses_rich_dispatcher(monkeypatch):
    called = {}

    import agent_browser.facade_do as facade_do

    monkeypatch.setattr(facade_do, "_dispatch_action", lambda *a, **k: (called.setdefault("ok", True), {"ok": True})[1])
    refs = [{"ref": "@e1", "cssSelector": "#x"}]
    r = facade_go._execute_do_dispatch(1, "T1", "press @e1 Enter", refs)
    assert r["ok"] is True and called.get("ok") is True


def test_cmd_go_envelope_fails_on_navigation_error(monkeypatch):
    monkeypatch.setattr(facade_go, "ensure_tab", lambda *a, **k: {"ok": True, "tab": {"id": "T1"}})
    monkeypatch.setattr(facade_go, "wait_ready", lambda *a, **k: {"ok": True, "state": {"url": "chrome-error://chromewebdata/"}})
    monkeypatch.setattr(facade_go, "_navigation_check", lambda *a, **k: {"ok": False, "error": "chrome_error_page"})
    monkeypatch.setattr(facade_go, "_snapshot_refs", lambda *a, **k: {"url": "chrome-error://chromewebdata/", "title": "", "refs": [], "counts": {}})
    monkeypatch.setattr(facade_go, "write_refs", lambda *a, **k: None)
    monkeypatch.setattr(facade_go, "is_agent_mode", lambda args: False)
    monkeypatch.setattr(facade_go, "emit", lambda payload, compact=True: payload)

    args = argparse.Namespace(url="file:///nonexistent", do=None, wait_for=None, reuse=False, agent=False, human=False, port=1)
    payload = facade_go.cmd_go(args)
    assert payload["ok"] is False and payload["failure"]["error_class"] == "navigation_failed"


def test_cmd_go_includes_target_id_in_envelope(monkeypatch):
    monkeypatch.setattr(facade_go, "ensure_tab", lambda *a, **k: {"ok": True, "tab": {"id": "T1"}})
    monkeypatch.setattr(facade_go, "wait_ready", lambda *a, **k: {"ok": True, "state": {"url": "https://x/"}})
    monkeypatch.setattr(facade_go, "_navigation_check", lambda *a, **k: {"ok": True, "details": {"url": "https://x/"}})
    monkeypatch.setattr(facade_go, "_snapshot_refs", lambda *a, **k: {"url": "https://x/", "title": "x", "refs": [], "counts": {}})
    monkeypatch.setattr(facade_go, "write_refs", lambda *a, **k: None)
    monkeypatch.setattr(facade_go, "is_agent_mode", lambda args: False)
    monkeypatch.setattr(facade_go, "emit", lambda payload, compact=True: payload)

    args = argparse.Namespace(url="https://x/", do=None, wait_for=None, reuse=False, agent=False, human=False, port=1)
    payload = facade_go.cmd_go(args)
    assert payload["ok"] is True and payload["data"]["targetId"] == "T1"


def test_open_and_scan_alias_parses_as_go():
    args = build_parser().parse_args(["open-and-scan", "https://x.example/", "--mode", "refs", "--port", "19222"])
    assert args.func.__name__ == "cmd_scan"
