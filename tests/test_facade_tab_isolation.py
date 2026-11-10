from __future__ import annotations

import pytest

from agent_browser import auto_recover


@pytest.fixture(autouse=True)
def _base(monkeypatch):
    monkeypatch.setenv("AB_SESSION_ID", "agent-a")
    monkeypatch.setattr(auto_recover, "ensure_bridge", lambda port: {"ok": True})
    monkeypatch.setattr(auto_recover, "_adopt_owned_popups", lambda port: [])
    monkeypatch.setattr(auto_recover, "_bypass_csp", lambda *args: None)
    monkeypatch.setattr("agent_browser.target_lifecycle.gc_orphan_leases", lambda port, **kwargs: {})
    monkeypatch.setattr("agent_browser.commands.page.wait_ready", lambda *args, **kwargs: {"ok": True})


def test_followup_never_uses_foreign_global_page(monkeypatch):
    monkeypatch.setattr("agent_browser.state.read_refs", lambda **k: {})
    monkeypatch.setattr("agent_browser.target_lifecycle.current_session_lease", lambda port, role=None: None)
    monkeypatch.setattr(auto_recover.cdp, "tabs", lambda port: [{"id": "FOREIGN", "type": "page"}])

    result = auto_recover.ensure_tab(1)

    assert result["ok"] is False
    assert result["error"] == "session_has_no_tab_lease"


def test_foreign_sticky_binding_fails_closed(monkeypatch):
    monkeypatch.setattr("agent_browser.state.read_refs", lambda **k: {"targetId": "FOREIGN"})
    monkeypatch.setattr(
        "agent_browser.target_lifecycle.target_ownership",
        lambda target_id, owner, port=None: {"ok": False, "error": "target_owned_by_other_session"},
    )

    result = auto_recover.ensure_tab(1)

    assert result["ok"] is False
    assert result["error"] == "sticky_target_not_owned"


def test_normal_go_reuses_and_navigates_primary(monkeypatch):
    primary = {
        "leaseId": "LP",
        "targetId": "PRIMARY",
        "owner": "session-agent-a",
        "purpose": "go-primary",
        "role": "primary",
        "ttlSec": 86400,
    }
    monkeypatch.setattr(
        "agent_browser.target_lifecycle.current_session_lease",
        lambda port, role=None: primary if role in {None, "primary"} else None,
    )
    monkeypatch.setattr(auto_recover.cdp, "tabs", lambda port: [{"id": "PRIMARY", "type": "page", "url": "old"}])
    navigated = []
    monkeypatch.setattr(
        auto_recover.cdp,
        "navigate_tab",
        lambda port, target_id, url: navigated.append((target_id, url)) or {"ok": True},
    )
    monkeypatch.setattr(
        "agent_browser.target_lifecycle.register_target_lease",
        lambda tab, **kwargs: {**primary, "url": tab["url"]},
    )
    monkeypatch.setattr(
        "agent_browser.target_lifecycle.resolve_target",
        lambda **kwargs: pytest.fail("primary reuse must not create a target"),
    )

    result = auto_recover.ensure_tab(1, url="https://next.example/")

    assert result["ok"] is True
    assert result["tab"]["id"] == "PRIMARY"
    assert result["source"] == "primary_reused"
    assert navigated == [("PRIMARY", "https://next.example/")]


@pytest.mark.parametrize(
    ("new_tab", "expected_role", "expected_source"),
    [(False, "primary", "primary_opened"), (True, "secondary", "secondary_opened")],
)
def test_go_creation_role_is_explicit(monkeypatch, new_tab, expected_role, expected_source):
    monkeypatch.setattr("agent_browser.target_lifecycle.current_session_lease", lambda port, role=None: None)
    seen = {}

    def resolve_target(**kwargs):
        seen.update(kwargs)
        return {
            "ok": True,
            "target": {"id": "CREATED", "type": "page", "url": kwargs["target"]},
            "lease": {"leaseId": "LC", "targetId": "CREATED", "role": kwargs["role"]},
        }

    monkeypatch.setattr("agent_browser.target_lifecycle.resolve_target", resolve_target)
    monkeypatch.setattr(auto_recover.time, "sleep", lambda _seconds: None)

    result = auto_recover.ensure_tab(1, url="https://new.example/", new_tab=new_tab)

    assert result["ok"] is True
    assert result["source"] == expected_source
    assert seen["role"] == expected_role
    assert seen["open_policy"] == "new"


def test_target_verify_parser_requires_exact_pair():
    from agent_browser.parser import build_parser

    args = build_parser().parse_args(["target", "verify", "--target-id", "T1", "--lease-id", "L1"])
    assert args.target_command == "verify"
    assert args.target_id == "T1"
    assert args.lease_id == "L1"


def test_version_parser_is_structured():
    from agent_browser.parser import build_parser

    args = build_parser().parse_args(["version"])
    assert args.func.__name__ == "cmd_version"
