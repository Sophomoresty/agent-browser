"""User-tab cleanup from the extension, CLI and a disconnecting MCP client."""

import io
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_browser import state_db, user_chrome
from agent_browser.user_chrome_bundle import install
from agent_browser.user_chrome_bundle.runtime import bridge, legacy


@pytest.mark.skipif(not shutil.which("node"), reason="Chrome worker fixture requires Node")
def test_background_worker_lifetime(tmp_path):
    extension = tmp_path / "extension"
    shutil.copytree(install.BUNDLE_ROOT / "extension", extension)
    (extension / "package.json").write_text('{"type":"module"}')
    fixture = Path(__file__).with_name("user_chrome_cleanup.mjs")
    subprocess.run(["node", str(fixture), str(extension / "background.js")], check=True, timeout=10)


def test_extension_and_runtime_versions_match():
    manifest = json.loads((install.BUNDLE_ROOT / "extension/manifest.json").read_text())
    assert bridge.VERSION == manifest["version"] == "3.2.0"
    assert f"v{bridge.VERSION}" in (install.BUNDLE_ROOT / "extension/popup.html").read_text()


def test_mcp_group_name_is_validated_before_browser_access(monkeypatch):
    calls = []
    monkeypatch.setattr(bridge, "rpc", lambda method, args: calls.append((method, args)) or {})
    spec = next(s for s in bridge.TOOLS if s["name"] == "browser_open")
    assert spec["inputSchema"]["properties"]["taskName"]["maxLength"] == 32
    args = {"profileId": "p", "url": "https://example.test/"}
    for invalid in ["  ", "x" * 33, "https://example.test/", "person@example.test", "a\nb", True]:
        with pytest.raises(bridge.BridgeError):
            bridge.call_tool("browser_open", {**args, "taskName": invalid}, "one")
    assert not calls
    bridge.call_tool("browser_open", {**args, "taskName": "  核对  部署  "}, "one")
    assert calls == [("open", {**args, "taskName": "核对 部署", "sessionId": "one"})]


@pytest.fixture
def modern(user_browser, monkeypatch):
    """Add the extension's complete lease inventory to the existing v3 fixture."""
    previous = user_browser.call

    def call(method, args):
        if method not in ("browser_tabs", "browser_release"):
            return previous(method, args)
        user_browser.calls.append((method.removeprefix("browser_"), args.copy()))
        rows = user_browser.rows[args["profileId"]]
        owned = [tid for tid, t in rows.items() if user_chrome.owned(t)]
        if method == "browser_tabs":
            return {"structuredContent": {"tabs": list(rows.values()), "leasedTabIds": owned}}
        released = [tid for tid in owned if "tabId" not in args or args["tabId"] == tid]
        closed = []
        for tid in released:
            t = rows[tid]
            t.update(owned=False)
            del t["sessionId"]
            if t.get("closeEligible") and args.get("closeCreated", True):
                closed.append(tid)
                del rows[tid]
        return {
            "structuredContent": {
                "released": len(released),
                "releasedIds": released,
                "closed": len(closed),
                "closedIds": closed,
            }
        }

    monkeypatch.setattr(user_browser, "call", call)
    return user_browser


def test_default_cleanup_and_explicit_handoff(modern):
    a = modern.acquire()
    assert a["cleanup"]["finish"].endswith("release --all")
    modern.rows["p"][7]["closeEligible"] = True
    result = modern.run("release", "--user", "--tab", "7")["data"]
    assert result["closed"] == 1 and result["verified"]
    modern.acquire()
    modern.rows["p"][7]["closeEligible"] = True
    assert modern.run("release", "--user", "--keep")["data"]["closed"] == 0
    assert not modern.rows["p"][7]["owned"]


@pytest.mark.parametrize("flags", [[], ["--close-created"], ["--all"]])
@pytest.mark.parametrize("stage", ["pending", "committed"])
def test_cleanup_accepts_only_confirmed_agent_navigations(modern, monkeypatch, flags, stage):
    modern.acquire()
    tab = modern.rows["p"][7]
    tab.update(
        created=True, url="https://x.example/redirect", closeEligible=stage == "committed", agentNavigation=stage
    )
    original = modern.call

    def commit_on_release(method, args):
        if method == "browser_release":
            tab.update(closeEligible=True, agentNavigation="committed", url="https://x.example/final")
        return original(method, args)

    monkeypatch.setattr(modern, "call", commit_on_release)
    live = modern.run("tabs", "--user")["data"]["tabs"][0]
    assert live["agentNavigation"] == stage
    assert modern.run("do", "@e1", "click", "--user", code=1)["failure"]["error_class"] == "url_changed"
    assert not modern.count("click")
    result = modern.run("release", "--user", *flags)["data"]
    assert result["closed"] == 1 and result["verified"]
    assert not modern.rows["p"] and modern.count("release") == 1


@pytest.mark.parametrize(
    "change",
    [
        {"agentNavigation": "unknown"},
        {"agentNavigation": "pending", "active": True, "closeEligible": False},
        {"created": False},
        {"pinned": True},
        {"audible": True},
        {"closeEligible": False},
    ],
)
def test_changed_url_never_overrides_takeover_or_missing_proof(modern, change):
    modern.acquire()
    tab = modern.rows["p"][7]
    tab.update(created=True, url="https://x.example/changed", closeEligible=True, agentNavigation="committed")
    tab.update(change)
    failed = modern.run("release", "--user", "--close-created", code=1)
    assert failed["failure"]["error_class"] == "close_protected" and modern.count("release") == 0
    assert modern.run("release", "--user")["data"]["closed"] == 0
    assert 7 in modern.rows["p"] and not tab["owned"]


def test_legacy_client_can_still_explicitly_handoff(monkeypatch):
    driver = legacy.NativeDriver()
    calls = []

    def rpc(method, args=None):
        if method == "profiles":
            return {"profiles": [{"id": "p", "connected": True}, {"id": "q", "connected": False}]}
        assert method == "release"
        calls.append(args)
        return {"released": 1, "closed": 0}

    monkeypatch.setattr(driver.bridge, "rpc", rpc)
    driver.release()
    driver.release(close_created=False)
    scope = {"sessionId": driver.session_id, "profileId": "p"}
    assert calls == [scope, {**scope, "closeCreated": False}]


def test_batch_only_releases_selected_session_and_profile(modern):
    modern.profiles.append({"id": "q", "name": "Other", "connected": True, "paused": False})
    modern.acquire()
    modern.acquire("https://x.example/second")
    modern.acquire(profile="q")
    modern.rows["p"][7]["closeEligible"] = True
    modern.rows["p"][8]["closeEligible"] = False
    modern.rows["p"][9] = {**modern.rows["p"][7], "id": 9, "sessionId": "someone-else"}
    route = ("--user", "--profile", "p")
    result = modern.run(*route, "release", "--all")["data"]
    assert result["closedIds"] == [7] and result["releasedIds"] == [7, 8] and result["verified"]
    assert set(modern.rows["p"]) == {8, 9} and modern.rows["p"][9]["owned"]
    assert modern.rows["q"][7]["owned"] and not modern.rows["p"][8]["owned"]
    assert modern.run(*route, "release", "--all")["data"]["alreadyReleased"]
    assert modern.count("release") == 1
    assert state_db.user_state()["profiles"]["q"]


def test_expiry_reconciles_only_authoritatively_absent_leases(modern):
    modern.acquire()
    del modern.rows["p"][7]
    assert not modern.run("tabs", "--user")["data"]["leases"]
    assert not state_db.user_state()["profiles"]["p"]
    assert modern.count("release") == 0
    modern.acquire()
    assert modern.count("open") == 2


def test_keep_all_returns_unrecorded_and_known_tabs_without_closing(modern):
    modern.acquire()
    modern.rows["p"][7]["closeEligible"] = True
    # The extension may have opened another page before its acknowledgement was lost.
    modern.rows["p"][8] = {**modern.rows["p"][7], "id": 8}
    result = modern.run("release", "--user", "--all", "--keep")["data"]
    assert result["verified"] and result["releasedIds"] == [7, 8] and result["closedIds"] == []
    assert set(modern.rows["p"]) == {7, 8} and not any(row["owned"] for row in modern.rows["p"].values())


@pytest.mark.parametrize("fault", ["wrong_id", "hidden_lease"])
def test_single_release_requires_matching_receipt_and_no_remaining_lease(modern, monkeypatch, fault):
    modern.acquire()
    original = modern.call

    def call(method, args):
        result = original(method, args)
        if method == "browser_release" and fault == "wrong_id":
            result["structuredContent"]["releasedIds"] = [8]
        if method == "browser_tabs" and fault == "hidden_lease" and modern.count("release"):
            result["structuredContent"] = {"tabs": [], "leasedTabIds": [7]}
        return result

    monkeypatch.setattr(modern, "call", call)
    failed = modern.run("release", "--user", "--tab", "7", code=1)
    assert failed["failure"]["error_class"] == "release_unconfirmed"
    assert "7" in state_db.user_state()["profiles"]["p"] and modern.count("release") == 1


def test_batch_preserves_state_on_inconsistent_inventory_or_lost_ack(modern, monkeypatch):
    modern.acquire()
    original = modern.call

    def call(method, args):
        if method == "browser_release":
            result = original(method, args)
            result["structuredContent"]["closedIds"] = [999]
            return result
        return original(method, args)

    monkeypatch.setattr(modern, "call", call)
    failed = modern.run("--user", "release", "--all", code=1)
    assert failed["failure"]["error_class"] == "release_unconfirmed" and not failed["failure"]["replay"]
    assert "7" in state_db.user_state()["profiles"]["p"]
    assert not modern.run("tabs", "--user")["data"]["leases"]
    assert modern.count("release") == 1


@pytest.mark.parametrize(
    "flags", [["--all", "--tab", "7"], ["--all", "--close-created"], ["--keep", "--close-created"]]
)
def test_conflicting_release_never_reaches_browser(user_browser, flags, capsys):
    from agent_browser import cli

    try:
        code = cli.main(["release", "--user", *flags])
    except SystemExit as exc:
        code = exc.code
    assert code == 2
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "invalid_args"
    assert not user_browser.calls


def test_old_extension_cannot_claim_batch_success(user_browser):
    user_browser.acquire()
    failed = user_browser.run("release", "--user", "--all", code=1)
    assert failed["failure"]["error_class"] == "extension_reload_required"
    assert failed["failure"]["recovery"]["action"] == "reload_extension"
    assert user_browser.count("release") == 0


def test_session_teardown_exposes_verified_cleanup_without_crossing_profiles(modern):
    import shlex

    opened = modern.acquire()
    modern.rows["p"][7]["closeEligible"] = True
    result = modern.run("session", "destroy", opened["sessionId"], "--force", code=1)
    command = result["failure"]["recovery"]["command"]
    assert command == opened["cleanup"]["finish"] == result["data"]["cleanupByProfile"]["p"]
    assert modern.count("release") == 0
    assert modern.run(*shlex.split(command)[1:])["data"]["verified"]
    assert not modern.rows["p"]


def test_mcp_eof_finishes_only_its_opened_profiles_without_starting_a_broker(monkeypatch):
    calls = []

    def rpc(method, args, **kw):
        calls.append((method, args.copy(), kw))
        return {"ok": True}

    def message(name, pid):
        args = {"profileId": pid}
        if name == "open":
            args["url"] = "https://example.test/"
        if name == "release":
            args["closeCreated"] = False
        return bridge.json_line(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "browser_" + name, "arguments": args},
            }
        )

    messages = [message("open", "p"), message("tabs", "q"), message("open", "r"), message("release", "r")]
    monkeypatch.setattr(bridge, "rpc", rpc)
    monkeypatch.setattr(
        bridge,
        "sys",
        SimpleNamespace(
            stdin=SimpleNamespace(buffer=io.BytesIO(b"".join(messages))), stdout=SimpleNamespace(buffer=io.BytesIO())
        ),
    )
    bridge.mcp_main()
    assert [a[0] for a in calls] == ["open", "tabs", "open", "release", "release"]
    assert calls[-1][1] == {"profileId": "p", "sessionId": calls[0][1]["sessionId"]}
    assert calls[-1][2]["start"] is False
