from __future__ import annotations

import json
from argparse import Namespace

from agent_browser.commands import tasks
from agent_browser.cookies import _candidate_cookie_urls, live_cookie_rows


def run_cookie_sync(capsys, **kwargs):
    defaults = dict(
        domain="try-chatapi.com",
        limit=5000,
        execute=False,
        compact=True,
        source="auto",
        live_port=28765,
        all_profiles=True,
    )
    defaults.update(kwargs)
    code = tasks.cmd_cookie_sync(Namespace(**defaults))
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_auto_cookie_sync_dry_run_prefers_sqlite_when_live_has_only_third_party_cookies(monkeypatch, capsys):
    def fake_live(domain, *, port, limit, include_values=True, **kwargs):
        return {
            "ok": True,
            "domain": domain,
            "source": "live-extension:28765",
            "count": 2,
            "cookies": [
                {"host_key": ".try-chatapi.com", "name": "__stripe_mid", "path": "/", "value": "m"},
                {"host_key": ".try-chatapi.com", "name": "__stripe_sid", "path": "/", "value": "s"},
            ],
        }

    def fake_sqlite(domain, *, limit, include_values, all_profiles):
        return {
            "ok": True,
            "domain": domain,
            "source": "sqlite:Default",
            "count": 1,
            "cookies": [
                {
                    "host_key": ".pixel.try-chatapi.com",
                    "name": "session",
                    "path": "/",
                    "encrypted_len": 64,
                    "value_present": False,
                },
            ],
        }

    monkeypatch.setattr(tasks, "live_cookie_rows", fake_live)
    monkeypatch.setattr(tasks, "read_user_cookie_rows", fake_sqlite)

    code, payload = run_cookie_sync(capsys)

    assert code == 0
    assert payload["data"]["sourceMode"] == "sqlite-fallback"
    assert payload["data"]["cookie_names"] == ["session"]
    assert payload["data"]["sourceAttempts"][0]["count"] == 2
    assert payload["data"]["sourceAttempts"][0]["authCandidateCount"] == 0


def test_auto_cookie_sync_dry_run_keeps_live_when_live_has_auth_cookie(monkeypatch, capsys):
    def fake_live(domain, *, port, limit, include_values=True, **kwargs):
        return {
            "ok": True,
            "domain": domain,
            "source": "live-extension:28765",
            "count": 1,
            "cookies": [{"host_key": ".pixel.try-chatapi.com", "name": "session", "path": "/", "value": "v"}],
        }

    def fail_sqlite(*args, **kwargs):
        raise AssertionError("sqlite should not be read when live has auth candidate")

    monkeypatch.setattr(tasks, "live_cookie_rows", fake_live)
    monkeypatch.setattr(tasks, "read_user_cookie_rows", fail_sqlite)

    code, payload = run_cookie_sync(capsys)

    assert code == 0
    assert payload["data"]["sourceMode"] == "live"
    assert payload["data"]["cookie_names"] == ["session"]
    assert payload["data"]["sourceAttempts"][0]["authCandidateCount"] == 1




def test_cookie_sync_execute_ignores_cf_clearance_and_cfuvid_as_auth_candidates(monkeypatch, capsys):
    def fake_live(domain, *, port, limit, include_values=True, **kwargs):
        return {
            "ok": True,
            "domain": domain,
            "source": "live-extension:28765",
            "count": 3,
            "cookies": [
                {"host_key": ".linux.do", "name": "cf_clearance", "path": "/", "value": "clear"},
                {"host_key": ".linux.do", "name": "_cfuvid", "path": "/", "value": "vid"},
                {"host_key": ".linux.do", "name": "g_state", "path": "/", "value": "g"},
            ],
        }

    def fake_sqlite(domain, *, limit, include_values, all_profiles):
        return {
            "ok": True,
            "domain": domain,
            "source": "sqlite:Default",
            "count": 0,
            "cookies": [],
            "checked": [
                {"path": "Default/Network/Cookies", "exists": True, "ok": True, "error": None},
            ],
        }

    monkeypatch.setattr(tasks, "live_cookie_rows", fake_live)
    monkeypatch.setattr(tasks, "read_user_cookie_rows", fake_sqlite)

    code, payload = run_cookie_sync(capsys)

    assert code == 1
    assert payload["ok"] is False
    assert payload["data"]["ready"] is False
    assert payload["data"]["authCandidateCount"] == 0
    assert payload["data"]["authState"] == "third_party_only"
    assert payload["failure"]["error_class"] == "third_party_cookies_only"




def test_cookie_sync_execute_stops_before_bridge_when_live_has_only_third_party_and_sqlite_locked(monkeypatch, capsys):
    def fake_live(domain, *, port, limit, include_values=True, **kwargs):
        return {
            "ok": True,
            "domain": domain,
            "source": "live-extension:28765",
            "count": 1,
            "cookies": [{"host_key": ".try-chatapi.com", "name": "__stripe_mid", "path": "/", "value": "m"}],
        }

    def fake_sqlite(domain, *, limit, include_values, all_profiles):
        return {
            "ok": True,
            "domain": domain,
            "source": "sqlite:Profile 1",
            "count": 0,
            "cookies": [],
            "checked": [
                {"path": "Default/Network/Cookies", "exists": True, "ok": False, "error": "Permission denied"},
                {"path": "Profile 1/Network/Cookies", "exists": True, "ok": True, "error": None},
            ],
        }

    def fail_bridge(*args, **kwargs):
        raise AssertionError("bridge should not be touched without auth cookie candidates")

    monkeypatch.setattr(tasks, "live_cookie_rows", fake_live)
    monkeypatch.setattr(tasks, "read_user_cookie_rows", fake_sqlite)
    monkeypatch.setattr(tasks.bridge, "ensure_bridge", fail_bridge)

    code, payload = run_cookie_sync(capsys, execute=True)

    assert code == 1
    assert payload["ok"] is False
    assert payload["failure"]["error_class"] == "third_party_cookies_only"
    assert (
        payload["failure"]["recovery"]["command"]
        == "agent-browser-cli cookie-sync --domain try-chatapi.com --all --source live --dry-run --compact"
    )
    assert payload["failure"]["recovery"]["sqlite_fallback_requires"] == [
        "fully exit user Chrome only if live extension cannot see the target site's auth cookies"
    ]
    assert payload["data"]["sourceMode"] == "live"
    assert payload["data"]["authCandidateCount"] == 0


def test_auto_cookie_sync_dry_run_reports_live_primary_when_sqlite_locked(monkeypatch, capsys):
    def fake_live(domain, *, port, limit, include_values=True, **kwargs):
        return {
            "ok": True,
            "domain": domain,
            "source": "live-extension:28765",
            "count": 0,
            "cookies": [],
            "attempts": [{"url": "https://try-chatapi.com/", "ok": True, "count": 0}],
        }

    def fake_sqlite(domain, *, limit, include_values, all_profiles):
        return {
            "ok": True,
            "domain": domain,
            "source": "sqlite:Default",
            "count": 0,
            "cookies": [],
            "checked": [
                {"path": "Default/Network/Cookies", "exists": True, "ok": False, "error": "Permission denied"},
            ],
        }

    monkeypatch.setattr(tasks, "live_cookie_rows", fake_live)
    monkeypatch.setattr(tasks, "read_user_cookie_rows", fake_sqlite)

    code, payload = run_cookie_sync(capsys)

    assert code == 1
    assert payload["data"]["sourceMode"] == "live"
    assert payload["data"]["sqliteLocked"] is True
    assert payload["failure"]["error_class"] == "cookie_source_locked"
    assert (
        payload["failure"]["recovery"]["command"]
        == "agent-browser-cli cookie-sync --domain try-chatapi.com --source live --dry-run --compact"
    )
    assert "fully exit user Chrome" not in payload["failure"]["recovery"]["requires"][0]
    assert "fallback_command" in payload["failure"]["recovery"]


def test_candidate_cookie_urls_only_include_related_hosts():
    urls = _candidate_cookie_urls(
        "try-chatapi.com",
        [
            {"url": "https://pixel.try-chatapi.com/path"},
            {"url": "https://nottry-chatapi.com/"},
            {"url": "chrome://settings/"},
        ],
    )

    assert urls == [
        "https://try-chatapi.com/",
        "http://try-chatapi.com/",
        "https://pixel.try-chatapi.com/path",
    ]


def test_candidate_cookie_urls_use_immediate_parent_not_public_suffix():
    urls = _candidate_cookie_urls("api.example.co.uk", [])

    assert "https://example.co.uk/" in urls
    assert "http://example.co.uk/" in urls
    assert "https://co.uk/" not in urls


def test_live_cookie_rows_filters_unrelated_cookie_domains(monkeypatch):
    monkeypatch.setattr(
        "agent_browser.cookies.live.live_sessions",
        lambda port: {"ok": True, "sessions": [{"id": 1, "url": "https://try-chatapi.com/"}]},
    )

    def fake_execute(port, structured_command, *, session_id, timeout):
        return {
            "ok": True,
            "result": {
                "data": [
                    {"domain": ".try-chatapi.com", "name": "session", "path": "/", "value": "ok"},
                    {"domain": ".nottry-chatapi.com", "name": "session", "path": "/", "value": "bad"},
                ]
            },
        }

    monkeypatch.setattr("agent_browser.cookies.live.live_execute", fake_execute)

    rows = live_cookie_rows("try-chatapi.com")

    assert rows["count"] == 1
    assert rows["cookies"][0]["host_key"] == ".try-chatapi.com"
    assert rows["cookies"][0]["value"] == "ok"


def test_live_cookie_rows_omits_values_when_not_requested(monkeypatch):
    monkeypatch.setattr(
        "agent_browser.cookies.live.live_sessions",
        lambda port: {"ok": True, "sessions": [{"id": 1, "url": "https://try-chatapi.com/"}]},
    )
    monkeypatch.setattr(
        "agent_browser.cookies.live.live_execute",
        lambda port, structured_command, *, session_id, timeout: {
            "ok": True,
            "result": {"data": [{"domain": ".try-chatapi.com", "name": "session", "path": "/", "value": "secret"}]},
        },
    )

    rows = live_cookie_rows("try-chatapi.com", include_values=False)

    assert rows["valuesIncluded"] is False
    assert rows["cookies"][0]["value_present"] is True
    assert "value" not in rows["cookies"][0]


def test_explicit_live_execute_no_cookies_reports_diagnostic_not_sqlite(monkeypatch, capsys):
    def fake_live(domain, *, port, limit, include_values=True, **kwargs):
        return {
            "ok": True,
            "domain": domain,
            "source": "live-extension:28765",
            "count": 0,
            "cookies": [],
            "attempts": [{"url": "https://getoken.tech/", "ok": True, "count": 0}],
            "sessionCount": 2,
            "valuesIncluded": include_values,
        }

    def fail_sqlite(*args, **kwargs):
        raise AssertionError("explicit live mode should not touch sqlite")

    monkeypatch.setattr(tasks, "live_cookie_rows", fake_live)
    monkeypatch.setattr(tasks, "read_user_cookie_rows", fail_sqlite)

    code, payload = run_cookie_sync(capsys, domain="getoken.tech", source="live", execute=True)

    assert code == 1
    assert payload["summary"] == "no auth cookie candidates available; execute skipped"
    assert payload["data"]["sourceMode"] == "live"
    assert payload["failure"]["error_class"] == "auth_state_missing"
    assert payload["failure"]["recovery"]["command"] == "agent-browser-cli live cookies --domain getoken.tech --compact"
    assert payload["failure"]["symptoms"] == [
        "live extension found no cookies for requested domain; this is not a sqlite lock"
    ]
