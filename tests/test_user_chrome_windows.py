"""A ready profile is not proof that every regular window has the extension."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_browser import user_chrome
from agent_browser import user_chrome_windows as mac
from agent_browser.commands import core
from agent_browser.user_chrome_bundle import install


@pytest.fixture
def windows(user_browser, monkeypatch, tmp_path):
    user_browser.profiles += [
        {"id": "retired", "name": "Old", "connected": False},
        {"id": "q", "name": "Two", "connected": True, "paused": False},
    ]
    user_browser.rows["p"][1] = {"id": 1, "windowId": 101, "url": "https://private.example/one"}
    user_browser.rows["q"][1] = {"id": 1, "windowId": 202, "url": "https://private.example/two"}
    rows = [{"windowId": n, "hasWebTab": True, "front": n == 101, "minimized": False} for n in (101, 202, 303)]
    prepared = []
    extension = str(tmp_path / "extension")

    def events(*args):
        if not args:
            return {"windows": [dict(row) for row in rows]}
        ids = json.loads(args[0])
        assert args[1] == extension
        prepared.extend(ids)
        return {"prepared": [{"windowId": n, "tabId": n + 1, "opened": False} for n in ids]}

    monkeypatch.setattr(core, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(install, "install", lambda: {"ok": True, "changed": False, "extension": extension})
    monkeypatch.setattr(mac, "_apple_events", events)
    return user_browser, rows, prepared


def test_doctor_requires_live_window_matches_not_historical_profile_count(windows):
    client, _, prepared = windows
    health = client.run("doctor", "--user")
    assert health["data"]["ready"] == 2 and health["data"]["registered"] == 3
    assert not client.count("tabs")
    reply = client.run("doctor", "--user", "--windows", code=1)
    data = reply["data"]
    assert data["readyWindows"] == 2 and data["profileRequired"]
    assert [row.get("profileId") for row in data["windows"]] == ["p", "q", None]
    assert "private.example" not in json.dumps(reply)
    assert reply["failure"]["recovery"]["command"] == "br setup --connect 303"
    assert reply["failure"]["recovery"]["requiresConfirmation"]
    assert not prepared and not client.count("open")


def test_prepare_only_the_missing_window_and_reverify_without_opening_more(windows):
    client, rows, prepared = windows
    pending = client.run("setup", "--connect", "all", code=1)
    assert prepared == [303]
    assert pending["failure"]["error_class"] == "extension_load_required"
    assert pending["failure"]["replay"] is False
    assert pending["failure"]["recovery"]["action"] == "check_extension"
    assert pending["failure"]["recovery"]["ifMissing"] == "load_unpacked"
    assert pending["data"]["prepared"] == [{"windowId": 303, "tabId": 304, "opened": False}]
    assert "ok" not in pending["data"]
    assert client.run("setup", "--connect", "101")["data"]["readyWindows"] == 1
    client.profiles.append({"id": "r", "name": "Three", "connected": True, "paused": False})
    client.rows["r"] = {1: {"id": 1, "windowId": 303, "url": "https://example.test/"}}
    assert client.run("setup", "--connect", "all")["data"]["readyWindows"] == 3
    assert client.run("doctor", "--user", "--windows")["data"]["ready"] == 3
    rows.append({"windowId": 404, "hasWebTab": True, "front": False, "minimized": False})
    client.rows["r"][2] = {"id": 2, "windowId": 404, "url": "https://example.test/"}
    proof = client.run("doctor", "--user", "--windows")["data"]
    assert proof["readyWindows"] == 4 and proof["ready"] == 3
    assert prepared == [303]


def test_do_not_guess_when_paused_blank_ambiguous_or_absent(windows):
    client, rows, prepared = windows
    client.profiles[0]["paused"] = True
    rows[-1]["hasWebTab"] = False
    result = client.run("setup", "--connect", "all", code=1)
    assert result["failure"]["recovery"]["action"] == "check_paused_profile"
    assert result["data"]["windows"][-1]["status"] == "check_paused_profile"
    client.profiles[0]["paused"] = False
    assert client.run("setup", "--connect", "303", code=1)["failure"]["recovery"]["action"] == "open_http_or_https_tab"
    assert client.run("setup", "--connect", "404", code=1)["failure"]["error_class"] == "window_not_found"
    client.rows["q"][1]["windowId"] = 101
    assert client.run("setup", "--connect", "all", code=1)["failure"]["error_class"] == "ambiguous_window"
    assert not prepared


def test_skip_minimized_windows_without_losing_verified_connections(windows):
    client, rows, prepared = windows
    rows[1]["minimized"] = rows[2]["minimized"] = True
    reply = client.run("setup", "--connect", "all", code=1)
    assert reply["data"]["readyWindows"] == 2
    assert reply["data"]["windows"][-1]["status"] == "window_minimized"
    assert reply["failure"]["recovery"]["action"] == "restore_target_window" and not prepared


def test_replaced_bundle_requires_reload_even_with_an_online_worker(windows, monkeypatch):
    client, _, prepared = windows
    changed = {**install.install(), "changed": True, "reloadRequired": True}
    monkeypatch.setattr(install, "install", lambda: changed)
    result = client.run("setup", "--connect", "101", code=1)
    assert result["failure"]["error_class"] == "extension_reload_required"
    assert result["failure"]["recovery"]["action"] == "reload_extension"
    assert result["data"]["reloadProfileIds"] == ["p"] and not prepared
    mixed = client.run("setup", "--connect", "all", code=1)
    assert mixed["data"]["reloadProfileIds"] == ["p", "q"] and prepared == [303]
    assert mixed["failure"]["error_class"] == "extension_load_required"
    assert mixed["failure"]["recovery"]["ifConnected"] == "reload_extension"
    fresh = client.run("setup", "--connect", "303", code=1)
    assert "reloadProfileIds" not in fresh["data"]
    assert fresh["failure"]["recovery"]["ifMissing"] == "load_unpacked"


def test_unavailable_broker_still_allows_explicit_first_install(windows, monkeypatch):
    client, _, prepared = windows

    def offline():
        raise user_chrome.UserError("broker_offline", "runtime")

    monkeypatch.setattr(user_chrome, "profiles", offline)
    result = client.run("setup", "--connect", "202", code=1)
    assert result["data"]["bridge"] == "broker_offline" and prepared == [202]


def test_apple_events_failure_is_reported_without_replaying(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("osascript", 20)

    monkeypatch.setattr(mac, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(mac.subprocess, "run", timeout)
    with pytest.raises(user_chrome.UserError, match="chrome_window_unconfirmed"):
        mac._apple_events()


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS JavaScript for Automation")
@pytest.mark.parametrize("scenario", ["slow", "tab_changed", "never_front"])
def test_wait_for_focus_without_replaying_ui_actions(scenario):
    # Run the real JXA logic with local stand-ins. No real Chrome or Finder events.
    fixture = r"""
    function run(argv) {
      let now=0, raised=Infinity, activations=0, moves=0, reveals=0, selections=0;
      const delay=seconds=>{now+=seconds;}, Path=path=>path;
      const tab={id:()=>40, url:()=>argv[0]==='tab_changed' && now>.3 ? 'about:blank' : 'chrome://extensions/'};
      const tabs=()=>[tab]; tabs[0]=tab;
      const other={mode:()=>'normal',id:()=>1};
      const target={mode:()=>'normal',id:()=>2,minimized:()=>false,tabs,activeTab:tab,
        set activeTabIndex(n){selections++;},
        set index(n){moves++;if(now>=.45 && argv[0]!=='never_front')raised=now;}};
      const windows=()=>[other,target];
      Object.defineProperty(windows,'0',{get:()=>now>=raised+.45 ? target : other});
      const chrome={windows,running:()=>true,frontmost:()=>now>=.45,activate:()=>{activations++;}};
      const finder={activate:()=>{},reveal:()=>{reveals++;},selection:()=>[{url:()=>'file:///tmp/fixture/'}]};
      const Application=id=>id==='com.google.Chrome'?chrome:finder;
      const prepare=(()=>{ /* SCRIPT */ return run; })();
      const result=JSON.parse(prepare(['[2]','/tmp/fixture']));
      return JSON.stringify({result,activations,moves,reveals,selections});
    }
    """
    reply = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-", scenario],
        input=fixture.replace("/* SCRIPT */", mac._CHROME),
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    observed = json.loads(reply.stdout)
    assert observed["activations"] == observed["selections"] == 1
    if scenario == "slow":
        assert "error" not in observed["result"] and observed["moves"] == observed["reveals"] == 1
    else:
        assert observed["result"]["error"] == "chrome_window_changed" and not observed["reveals"]
        assert observed["moves"] == (0 if scenario == "tab_changed" else 1)


def test_partial_preparation_reports_even_unconfirmed_opened_windows(monkeypatch):
    partial = {
        "error": "extension_page_unconfirmed",
        "prepared": [{"windowId": 101, "tabId": 9, "opened": True}],
        "openedWindowIds": [101, 202],
    }
    monkeypatch.setattr(mac, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(
        mac.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=json.dumps(partial))
    )
    with pytest.raises(user_chrome.UserError, match="extension_page_unconfirmed") as exc:
        mac._apple_events("[101,202]", "/unused")
    assert exc.value.details["openedWindowIds"] == [101, 202]
    assert exc.value.details["prepared"] == partial["prepared"]


def test_non_mac_window_check_points_at_portable_doctor(user_browser, monkeypatch):
    monkeypatch.setattr(mac, "sys", SimpleNamespace(platform="linux"))
    reply = user_browser.run("doctor", "--user", "--windows", code=1)
    assert reply["failure"]["error_class"] == "unsupported_platform"
    assert reply["failure"]["recovery"]["command"] == "br doctor --user"


def test_window_diagnostics_are_opt_in(user_browser):
    user_browser.run("doctor", "--windows", code=2)
    user_browser.run("doctor", "--user", "--profile", "p", "--windows", code=2)
    assert not user_browser.calls


def test_discover_window_check_without_running_apple_events(user_browser, monkeypatch):
    from agent_browser import web_facade

    monkeypatch.setattr(web_facade, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(mac, "_apple_events", lambda: pytest.fail("unexpected Apple Events"))
    health = user_browser.run("doctor", "--user")["data"]
    assert health["windowCheck"] == "br doctor --user --windows"
    assert not user_browser.count("tabs")


@pytest.mark.parametrize(
    ("error", "action"),
    [("automation_denied", "allow_chrome_automation"), ("chrome_not_running", "open_regular_chrome_window")],
)
def test_window_check_reports_required_system_action(windows, monkeypatch, error, action):
    client, _, prepared = windows

    def unavailable():
        raise user_chrome.UserError(error, "chrome_windows")

    monkeypatch.setattr(mac, "_apple_events", unavailable)
    reply = client.run("doctor", "--user", "--windows", code=1)
    assert reply["failure"]["recovery"]["action"] == action and not prepared


def test_no_success_with_ambiguous_front_or_an_outdated_tab_listing(windows):
    client, rows, prepared = windows
    rows[1]["front"] = True
    assert client.run("setup", "--connect", "all", code=1)["failure"]["error_class"] == "invalid_windows"
    rows[1]["front"] = False
    rows[0]["hasWebTab"] = False
    result = client.run("setup", "--connect", "101", code=1)
    assert result["data"]["windows"][0]["status"] == "no_web_tab"
    assert not prepared


def test_do_not_assert_preparation_without_a_confirmed_tab(windows, monkeypatch):
    client, rows, _ = windows

    def events(*args):
        return {"prepared": [{"windowId": 303}]} if args else {"windows": rows}

    monkeypatch.setattr(mac, "_apple_events", events)
    result = client.run("setup", "--connect", "303", code=1)
    assert result["failure"]["error_class"] == "extension_page_unconfirmed"
    assert result["failure"]["replay"] is False
    assert "prepared" not in result["data"]


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "all tabs", "１２", "9" * 11])
def test_reject_invalid_window_before_install(value, capsys, monkeypatch):
    from agent_browser import cli

    monkeypatch.setattr(install, "install", lambda: pytest.fail("unexpected installation"))
    with pytest.raises(SystemExit) as exc:
        cli.main(["setup", "--connect", value])
    assert exc.value.code == 2
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "invalid_args"
