"""Functional tests for CLI selection, URL fencing and persisted user Chrome leases."""

from __future__ import annotations

import json

import pytest

from agent_browser import state_db, user_chrome, web_facade
from agent_browser.config import SESSION_ID

OTHER = {"id": "q", "name": "Two", "connected": True, "paused": False}


def test_task_label_selects_only_matching_tab_and_keeps_ownership_private(user_browser):
    url = "https://x.example/"
    assert "--task" in user_browser.run("doctor", "--user")["data"]["tabGroups"]
    assert "--task" in web_facade.user_schema("go")["options"]
    a = user_browser.run("go", url, "--user", "--task", " 查物流 ")["data"]
    b = user_browser.run("go", url, "--user", "--task", "对账")["data"]
    assert a["taskName"] == "查物流" and a["groupTitle"] == "查物流 · AB" and a["groupStatus"] == "grouped"
    assert a["tabId"] != b["tabId"] and a["groupId"] != b["groupId"]
    assert user_browser.run("go", url, "--user", "--task", "对账")["data"]["tabId"] == b["tabId"]
    assert user_browser.run("web", "open", url, "--task", "查物流")["data"]["tabId"] == a["tabId"]
    assert user_browser.run("go", url, "--user", code=1)["failure"]["error_class"] == "tab_required"
    user_browser.rows["p"][a["tabId"]]["sessionId"] = "another"
    rows = user_browser.run("tabs", "--user")["data"]["tabs"]
    assert rows[0]["busy"] and "taskName" not in rows[0] and "groupTitle" not in rows[0]
    assert rows[1]["groupTitle"] == "对账 · AB"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "  ",
        "x" * 33,
        "https://x.example/?private",
        "person@example.com",
        "zero\nwidth",
        "a\u202eb",
        "\ufeff",
        "\ufeff查物流",
        "查\ufeff物流",
    ],
)
def test_private_or_invalid_group_title_does_not_dispatch(user_browser, name):
    out = user_browser.run("go", "https://x.example/", "--task", name, "--user", code=2)
    assert out["failure"]["error_class"] == "invalid_args" and not user_browser.calls


def test_grouping_requires_extension_route_and_upgraded_extension(user_browser):
    for route in [[], ["--user", "--native", "--window", "40", "--new-tab"]]:
        user_browser.run("go", "https://x.example/", "--task", "查资料", *route, code=2)
    assert not user_browser.calls
    user_browser.profiles[0]["version"] = "3.1.1"
    stale = user_browser.run("go", "https://x.example/", "--user", "--task", "查资料", code=1)
    assert stale["failure"]["error_class"] == "extension_reload_required" and not user_browser.count("open")


def test_unconfirmed_group_keeps_cleanup_proof_and_stops_before_snapshot(user_browser, monkeypatch):
    previous = user_browser.call

    def missing_title(tool, args):
        result = previous(tool, args)
        if tool == "browser_open":
            result["structuredContent"].pop("groupTitle")
        return result

    monkeypatch.setattr(user_browser, "call", missing_title)
    failed = user_browser.run("go", "https://x.example/", "--user", "--task", "核对", code=1)
    assert failed["failure"]["error_class"] == "group_unconfirmed" and not failed["failure"]["replay"]
    assert failed["data"]["cleanup"]["command"].endswith("release --tab 7")
    assert not user_browser.count("snapshot")
    assert user_browser.run("release", "--user")["data"]["verified"]


@pytest.mark.parametrize("profiles", [[], [{**OTHER, "connected": False}], [{**OTHER, "paused": True}]])
def test_user_doctor_reports_unavailable_extension_without_taking_a_tab(user_browser, profiles, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_BROWSER_USER_CHROME_HOME", str(tmp_path))
    user_browser.profiles = profiles
    result = user_browser.run("doctor", "--user", code=1)
    assert result["data"]["ready"] == 0
    assert result["data"]["profiles"] == profiles
    assert result["failure"]["error_class"] == "no_profile"
    assert result["failure"]["recovery"] == {
        "command": "br --user doctor",
        "action": "check_extension",
        "settingsUrl": "chrome://extensions",
        "extensionPath": str(tmp_path / "extension"),
    }
    assert not user_browser.count("open") and not user_browser.count("tabs")


def test_profile_picks_only_ready_profile(user_browser):
    user_browser.profiles.insert(0, {**OTHER, "paused": True})
    assert user_browser.run("--user", "tabs")["data"]["profileId"] == "p"
    assert user_browser.run("tabs", "--user", "--profile", "Two", code=1)["failure"]["error_class"] == "profile_paused"
    user_browser.profiles[0].update(connected=False, paused=False)
    assert user_browser.run("--user", "--profile=q", "tabs", code=1)["failure"]["error_class"] == "profile_offline"


def test_ambiguous_profiles_and_names_never_select_first(user_browser):
    user_browser.profiles.append({**OTHER, "name": "One"})
    assert user_browser.run("doctor", "--user")["data"]["profileRequired"]
    for cmd in [("tabs", "--user"), ("--user", "--profile", "One", "tabs"), ("web", "open", "https://x.example/")]:
        assert user_browser.run(*cmd, code=1)["failure"]["error_class"] == "profile_required"
    assert not user_browser.count("tabs") and not user_browser.count("open")
    assert user_browser.run("tabs", "--user", "--profile", "q")["data"]["profileId"] == "q"


def test_snapshot_stops_on_url_change(user_browser):
    client = user_browser
    first = client.acquire()
    client.rows["p"][7]["url"] += "other"
    for args in [("look",), ("do", first["refs"][0]["ref"], "click"), ("eval", "x++")]:
        assert client.run("--user", *args, code=1)["failure"]["error_class"] == "url_changed"
    assert client.count("snapshot") == 1 and not client.count("click") and not client.count("evaluate")
    client.run("release", "--user", "--tab", "7")
    assert client.count("release") == 1


def test_find_matches_name_or_placeholder():
    els = [{"tag": "button", "name": "Create"}, {"tag": "input", "placeholder": "Label to proceed"}]
    assert web_facade._find(els, "create", "button")["name"] == "Create"
    assert web_facade._find(els, "label", "input")["tag"] == "input"
    assert web_facade._find(els, "nope", "button") is None
    with pytest.raises(user_chrome.UserError, match="ambiguous_element"):
        web_facade._find(els * 2, "create", "button")


def test_bridge_missing_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(user_chrome, "CLIENT", tmp_path / "nope.py")
    user_chrome._client.cache_clear()
    with pytest.raises(user_chrome.UserError, match="bridge_missing"):
        user_chrome.call("tabs")


def test_state_roundtrip_and_scoped_refs(user_browser):
    client = user_browser
    client.profiles.append(OTHER)
    a, b = client.acquire(), client.acquire(profile="q")
    assert a["tabId"] == b["tabId"] == 7 and a["refs"][0]["ref"] != b["refs"][0]["ref"]
    assert "do-not-emit" not in json.dumps(a) + json.dumps(state_db.user_state())
    assert (
        client.run("--user", "--profile", "q", "do", a["refs"][0]["ref"], code=1)["failure"]["error_class"]
        == "stale_ref"
    )
    assert not client.count("click")
    client.run("--user", "--profile", "q", "release", "--tab", "7")
    assert client.rows["p"][7]["owned"] and not client.rows["q"][7]["owned"]
    assert not state_db.delete_session(SESSION_ID)
    client.run("web", "release", "--profile", "p")
    assert state_db.delete_session(SESSION_ID)


def test_never_repeat_consumed_refs(user_browser):
    client = user_browser
    data = client.acquire()
    ref = data["refs"][1]["ref"]
    value = "local-sample-123"
    assert value not in str(client.run("do", "--user", ref, "fill", "--value", value))
    assert value not in json.dumps(state_db.user_state())
    assert client.run("--user", "do", ref, "fill", "x", code=1)["failure"]["error_class"] == "stale_ref"
    assert client.count("fill") == 1
    current = client.run("look", "--user", "--limit", "1")["data"]
    assert current["truncated"] and len(current["refs"]) == 1
    assert client.run("look", "--text", "--limit", "3", "--user")["data"]["text"] == "Exa"
    assert client.run("--user", "do", current["refs"][0]["ref"], code=1)["failure"]["error_class"] == "stale_ref"


def test_active_pin_navigation_and_release_protection(user_browser):
    client = user_browser
    url = "https://x.example/"
    client.rows["p"][7] = {"id": 7, "url": url, "active": True}
    pin = ("--user", "--tab", "7")
    assert client.run("go", url, *pin, code=1)["failure"]["error_class"] == "user_active_tab"
    assert client.run("go", url + "next", *pin, "--active", code=1)["failure"]["error_class"] == "user_tab_protected"
    assert not client.count("open")
    client.run("go", url + "next", *pin, "--active", "--allow-user-navigation")
    assert client.run("release", *pin, "--close-created", code=1)["failure"]["error_class"] == "close_protected"
    assert not client.count("release")
    client.run("release", *pin)
    assert not client.rows["p"][7]["owned"]


def test_release_checks_ack_and_remote_owner(user_browser):
    client = user_browser
    client.acquire()
    for count in (0, True, 1):
        client.replies["release"] = {"structuredContent": {"released": count, "closed": 0}}
        out = client.run("release", "--user", "--tab", "7", code=1)
        assert out["failure"]["error_class"] == "release_unconfirmed"
        assert "7" in state_db.user_state()["profiles"]["p"]
    del client.replies["release"]
    client.rows["p"][7]["sessionId"] = "foreign-session"
    assert "foreign-session" not in str(client.run("--user", "tabs"))
    assert client.run("release", "--user", code=1)["failure"]["error_class"] == "tab_busy"
    assert client.count("release") == 3


def test_acquire_partial_success_keeps_proof_and_cleanup(user_browser):
    client = user_browser
    client.replies["snapshot"] = {"isError": True}
    failed = client.run("--user", "go", "https://x.example/", code=1)
    assert failed["data"]["acquired"] and failed["data"]["tabId"] == 7
    assert failed["failure"]["stage"] == "snapshot" and client.count("open") == 1
    assert client.run("release", "--user", "--close-created")["data"]["closed"] == 1
    assert not client.rows["p"]


@pytest.mark.parametrize(
    "args",
    [
        ["--user", "go", "https://x.example/", "--context", "new"],
        ["go", "https://x.example/", "--user", "--allow-user-navigation"],
        ["--user", "go", "https://x.example/", "--active"],
        ["--user", "look", "--diff"],
        ["--user", "look", "-s", "body"],
        ["--user", "look", "--label", "managed"],
        ["look", "--user", "--port", "19222"],
        ["--user", "do", "@e1", "fill"],
        ["--user", "do", "@e1", "click", "--value", "wrong"],
        ["--user", "bridge-up"],
        ["--user", "close-tab", "7"],
        ["release", "--tab", "7"],
        ["look", "--profile", "p"],
        ["--user", "--profile", "q", "look", "--profile", "p"],
        ["--user", "browser-cdp-command", "Browser.close"],
        ["--user", "screenshot", "--full-page"],
        ["--user", "go", "https://user:secret@example.com"],
    ],
)
def test_mixed_routes_rejected_before_rpc(user_browser, args):
    out = user_browser.run(*args, code=2)
    assert out["failure"]["error_class"] == "invalid_args"
    assert not user_browser.calls and "secret" not in str(out)


def test_live_labels_never_guess(user_browser):
    assert user_browser.run("tabs", "--label", "son", code=1)["failure"]["error_class"] == "profile_not_found"
    user_browser.profiles[0]["name"] = "son"
    assert user_browser.run("tabs", "--label", "son")["data"]["profileId"] == "p"


def test_new_tab_ambiguity_requires_exact_pin(user_browser):
    user_browser.acquire()
    user_browser.run("go", "https://x.example/new", "--user", "--new-tab")
    assert user_browser.run("--user", "release", code=1)["failure"]["error_class"] == "tab_required"
    user_browser.run("release", "--tab", "7", "--user", "--close-created")
    assert list(user_browser.rows["p"]) == [8]


def test_unpinned_go_reuses_only_one_verified_session_tab(user_browser):
    client = user_browser
    url = "https://x.example/"
    client.rows["p"] = {n: {"id": n, "url": url, "windowId": n} for n in (5, 6)}
    assert client.acquire()["tabId"] == 7
    assert next(params for op, params in client.calls if op == "open")["reuse"] == "never"
    assert client.run("web", "open", url)["data"]["tabId"] == 7
    assert client.run("tabs", "--user")["data"]["tabs"][0]["windowId"] == 5
    client.run("go", url, "--user", "--new-tab")
    assert client.run("go", url, "--user", code=1)["failure"]["error_class"] == "tab_required"
    assert client.count("open") == 3
    assert not any(client.rows["p"][n].get("owned") for n in (5, 6))


def test_unpinned_go_does_not_reacquire_a_lost_lease(user_browser):
    client = user_browser
    client.acquire()
    client.rows["p"][7].update(owned=False)
    failed = client.run("go", "https://x.example/", "--user", code=1)
    assert failed["failure"]["error_class"] == "lease_required"
    assert client.count("open") == 1


def test_close_race_requires_target_to_be_gone(user_browser, monkeypatch):
    client = user_browser
    client.acquire()
    client.replies["release"] = {"structuredContent": {"released": 0, "closed": 1}}
    failed = client.run("release", "--user", "--close-created", code=1)
    assert failed["failure"]["stage"] == "verify_release"
    original = client.call

    def racing_close(tool, args):
        if tool == "browser_release":
            del client.rows["p"][7]
        return original(tool, args)

    monkeypatch.setattr(client, "call", racing_close)
    proof = client.run("release", "--user", "--close-created")["data"]
    assert proof["closed"] == 1 and proof["released"] == 0 and proof["verified"]


def test_private_queries_do_not_enter_lease_storage(user_browser):
    client = user_browser
    url = "https://x.example/resource?private=test-private-string-73"
    client.acquire(url)
    assert "test-private-string-73" not in json.dumps(state_db.user_state())
    assert client.run("look", "--user")["data"]["url"] == url
    client.rows["p"][7]["url"] += "more"
    assert client.run("look", "--user", code=1)["failure"]["error_class"] == "url_changed"


def test_reconcile_missing_web_page_with_specific_release(user_browser):
    client = user_browser
    client.acquire()
    del client.rows["p"][7]
    client.replies["release"] = {"structuredContent": {"released": 0, "closed": 0}}
    proof = client.run("release", "--user", "--tab", "7")["data"]
    assert proof["verified"] and proof["alreadyReleased"]
    assert client.count("release") == 1 and not state_db.user_state()["profiles"]["p"]


def test_session_destroy_refuses_live_user_lease_before_managed_cleanup(user_browser):
    user_browser.acquire()
    result = user_browser.run("session", "destroy", SESSION_ID, "--force", code=1)
    assert result["failure"]["error_class"] == "user_leases_pending"
    assert result["data"]["userTabs"] == {"p": ["7"]}
    assert user_browser.rows["p"][7]["owned"]
