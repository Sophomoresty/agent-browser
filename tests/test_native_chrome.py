"""Native routing never needs the extension, a real Chrome profile or a debug server."""

import json
import os
import shlex
import socket
import stat
import subprocess
import sys
from http.client import HTTPConnection
from urllib.parse import urlsplit

import pytest

from agent_browser import native_chrome as native
from agent_browser._entry import _use_runtime
from agent_browser.user_chrome import UserError
from agent_browser.user_chrome_bundle import install

URL = "https://example.test/"
ROUTE = ("--user", "--native", "--window", "7")


def window(wid, tab, front=False):
    return {"windowId": wid, "activeTabId": tab, "front": front, "minimized": False}


@pytest.fixture
def desktop(user_browser, tmp_path, monkeypatch):
    client = user_browser
    client.instance = "55:123"
    client.windows = [window(8, 81, True), window(7, 71)]
    client.steps = []
    client.probes = []
    client.marker = {"windowId": 7, "tabId": 73}
    client.tab_rows = [
        {"tabId": 71, "windowId": 7, "url": URL, "title": "Test", "active": True},
        {"tabId": 72, "windowId": 7, "url": "chrome://settings/", "active": False},
        {"tabId": 74, "windowId": 7, "url": "https://name@private.test/", "active": False},
    ]

    def launch(url):
        parsed = urlsplit(url)
        assert parsed.hostname == "127.0.0.1" and parsed.path.startswith("/agent-browser/")
        client.probes.append(url)
        conn = HTTPConnection("127.0.0.1", parsed.port, timeout=2)
        for path, headers, status in (
            ("/", {}, 404),
            (parsed.path, {"Host": "unrelated.test"}, 404),
            (parsed.path, {}, 200),
        ):
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            assert response.status == status
            if status == 200:
                assert response.getheader("Cache-Control") == "no-store"
            response.read()
        conn.close()

    def events(action, **args):
        client.steps.append(action)
        if action in client.replies:
            result = client.replies[action]
            if isinstance(result, Exception):
                raise result
            return result
        if action in ("snapshot", "inventory"):
            return {
                "windows": client.windows,
                "instance": client.instance,
                "previousIds": [w["activeTabId"] for w in client.windows],
            }
        if action in ("marker", "cleanup"):
            assert args["instance"] == client.instance and args["url"] == client.probes[-1]
            if action == "marker":
                return client.marker
            assert args["tabId"] == 73 and args["windowId"] == 7
            return {"windowId": 7, "cleared": True}
        assert args["windowId"] == 7
        if action == "tabs":
            return {"windowId": 7, "tabs": client.tab_rows}
        assert action in ("focus", "open") and args["url"] == URL
        assert args["tabId"] == (71 if action == "focus" else 0)
        return {"windowId": 7, "tabId": args["tabId"] or 75, "front": True, "opened": action == "open"}

    monkeypatch.setattr(native, "_DEFAULT", tmp_path / "native-default.json")
    monkeypatch.setattr(native, "_launch_probe", launch)
    monkeypatch.setattr(native, "_events", events)
    monkeypatch.setattr(install, "install", lambda: pytest.fail("must never install a bridge"))
    yield client
    assert not client.calls, "must not consult an extension"


def test_native_discovers_new_windows_without_setup_and_scopes_tabs(desktop):
    first = desktop.run("doctor", "--user", "--native")
    assert first["data"]["extensionRequired"] is False
    assert first["data"]["windows"] == desktop.windows and not desktop.probes
    assert not native._DEFAULT.exists()
    desktop.windows.append(window(9, 91))
    result = desktop.run("--user", "doctor", "--native", "--windows")
    assert len(result["data"]["windows"]) == 3
    assert "url" not in json.dumps(result) and "defaultWindowId" not in result["data"]
    result = desktop.run("tabs", *ROUTE)
    assert result["data"]["tabs"] == [{**desktop.tab_rows[0], "targetId": "71"}]
    assert desktop.run("list-tabs", *ROUTE, "--allow-domains", "else.test")["data"]["tabs"] == []
    desktop.tab_rows[0]["windowId"] = 8
    failed = desktop.run("tabs", *ROUTE, code=1)
    assert failed["failure"]["error_class"] == "invalid_tabs" and URL not in json.dumps(failed)


def test_setup_verifies_default_once_and_expires_binding_on_restart_or_close(desktop):
    data = desktop.run("setup", "--native")["data"]
    assert data["defaultWindowId"] == 7 and data["verified"] and not data["reused"]
    assert data["probeReceived"] and data["probeCleared"]
    assert desktop.steps == ["snapshot", "marker", "cleanup", "inventory"]
    assert stat.S_IMODE(native._DEFAULT.stat().st_mode) == 0o600
    assert json.loads(native._DEFAULT.read_bytes()) == {"windowId": 7, "instance": desktop.instance}
    assert desktop.probes[0] not in json.dumps(data)
    assert desktop.run("setup", "--native")["data"]["reused"] is True and len(desktop.probes) == 1
    assert desktop.run("doctor", "--native", "--user")["data"]["defaultWindowId"] == 7
    desktop.instance = "55:124"
    assert "defaultWindowId" not in desktop.run("doctor", "--native", "--user")["data"]
    assert not desktop.run("setup", "--native")["data"]["reused"]
    assert len(set(desktop.probes)) == 2
    desktop.windows.pop()
    assert "defaultWindowId" not in desktop.run("doctor", "--native", "--user")["data"]


def test_local_marker_never_waits_for_reverse_dns(desktop, monkeypatch):
    def denied(*args):
        pytest.fail("a numeric loopback address requires no reverse lookup")

    monkeypatch.setattr(socket, "gethostbyaddr", denied)
    result = desktop.run("setup", "--native")
    assert result["data"]["verified"] and result["data"]["probeCleared"]


def test_setup_creates_private_state_even_with_permissive_umask(desktop, tmp_path, monkeypatch):
    target = tmp_path / "new-state" / "native-default.json"
    monkeypatch.setattr(native, "_DEFAULT", target)
    previous = os.umask(0o022)
    try:
        desktop.run("setup", "--native")
    finally:
        os.umask(previous)
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "failure",
    [
        "automation_denied",
        "probe_unverified",
        "ambiguous_probe",
        "cleanup_unconfirmed",
        "chrome_window_changed",
        "chrome_restarted",
    ],
)
def test_setup_does_not_repeat_an_unconfirmed_request_or_cache_the_wrong_window(desktop, failure):
    if failure == "automation_denied":
        desktop.replies["snapshot"] = UserError(failure, "chrome_windows")
    elif failure == "probe_unverified":
        desktop.marker["tabId"] = 71  # An existing tab must never be closed.
    elif failure == "ambiguous_probe":
        desktop.replies["marker"] = UserError(failure, "match")
    elif failure == "cleanup_unconfirmed":
        desktop.replies["cleanup"] = {"windowId": 7, "cleared": False}
    elif failure == "chrome_restarted":
        desktop.replies["cleanup"] = UserError(failure, "cleanup")
    else:
        desktop.replies["inventory"] = {"instance": desktop.instance, "windows": [window(8, 81)]}
    result = desktop.run("setup", "--native", code=1)
    assert result["failure"]["error_class"] == failure and not result["failure"]["replay"]
    assert not native._DEFAULT.exists()
    assert len(desktop.probes) == (0 if failure == "automation_denied" else 1)
    assert desktop.steps.count("cleanup") == int(
        failure in ("cleanup_unconfirmed", "chrome_window_changed", "chrome_restarted")
    )


def test_launch_routes_once_through_system_chrome_only(monkeypatch, tmp_path):
    chrome = tmp_path / "Chrome"
    chrome.touch()
    monkeypatch.setattr(native, "_CHROME", chrome)
    calls = []
    monkeypatch.setattr(native.subprocess, "Popen", lambda args, **kwargs: calls.append(args))
    native._launch_probe("http://127.0.0.1:12345/proof")
    assert calls == [[str(chrome), "--profile-directory=Default", "http://127.0.0.1:12345/proof"]]


def test_no_http_receipt_cleans_only_the_new_marker_without_publishing_a_binding(desktop, monkeypatch):
    monkeypatch.setattr(native, "_PROBE_TIMEOUT", 0)
    monkeypatch.setattr(native, "_launch_probe", desktop.probes.append)
    result = desktop.run("setup", "--native", code=1)
    assert result["failure"]["error_class"] == "probe_not_received"
    assert result["data"]["probeCleared"] and not result["data"]["probeReceived"]
    assert len(desktop.probes) == 1 and not native._DEFAULT.exists()
    assert desktop.steps == ["snapshot", "marker", "cleanup"]


def test_preflight_rejects_another_installation_before_dispatch(desktop):
    desktop.replies["snapshot"] = UserError("unexpected_chrome_installation", "chrome_windows")
    result = desktop.run("setup", "--native", code=1)
    assert result["failure"]["error_class"] == "unexpected_chrome_installation"
    assert result["failure"]["recovery"]["action"] == "use_standard_chrome_installation"
    assert desktop.steps == ["snapshot"] and not desktop.probes


@pytest.mark.parametrize(
    "code,action",
    [
        ("ambiguous_chrome_process", "identify_single_chrome_process"),
        ("probe_missing", "locate_verification_tab"),
        ("ambiguous_probe", "inspect_duplicate_verification_tabs"),
    ],
)
def test_setup_recovery_identifies_failed_step(desktop, code, action):
    stage = "snapshot" if code == "ambiguous_chrome_process" else "marker"
    desktop.replies[stage] = UserError(code, "chrome_windows")
    result = desktop.run("setup", "--native", code=1)
    assert result["failure"]["recovery"]["action"] == action
    assert not result["failure"]["replay"] and "cleanup" not in desktop.steps


def test_native_switch_is_scoped_to_go_options(monkeypatch):
    monkeypatch.delenv("AB_DISABLE_RUNTIME", raising=False)
    monkeypatch.delenv("AB_RUNTIME_DAEMON", raising=False)
    assert not _use_runtime(["--user", "go", URL, "--native", "--window", "7", "--new-tab"])
    assert _use_runtime(["eval", "--", "--native"])
    assert _use_runtime(["go", "--", "--native"])
    assert _use_runtime(["go", URL, "--new-tab"])


@pytest.mark.parametrize("url", ["https://EXAMPLE.test", "https://example.test:443/", "HTTPS://EXAMPLE.TEST:0443"])
def test_new_tab_accepts_browser_normalization(desktop, url):
    result = desktop.run("go", url, *ROUTE, "--new-tab")
    assert result["data"]["opened"] and desktop.steps == ["open"]


@pytest.mark.parametrize(
    "url,expected",
    [
        ("HTTP://EXAMPLE.test:80?X=One%2FTwo#A", "http://example.test/?X=One%2FTwo#A"),
        (
            "https://EXAMPLE.test:8443/Path?next=http://Alt.Test/#F",
            "https://example.test:8443/Path?next=http://Alt.Test/#F",
        ),
        ("http://[::1]:80/", "http://[::1]/"),
        ("https://[::1]:444?#", "https://[::1]:444/?#"),
    ],
)
def test_only_new_tabs_normalize_the_http_authority(user_browser, monkeypatch, url, expected):
    calls = []

    def events(action, **params):
        calls.append((action, params["url"]))
        return {"windowId": 7, "tabId": 71, "front": True, "opened": action == "open"}

    monkeypatch.setattr(native, "_events", events)
    user_browser.run("go", url, *ROUTE, "--new-tab")
    user_browser.run("go", url, *ROUTE, "--active", "--tab", "71")
    assert calls == [("open", expected), ("focus", url)]


@pytest.mark.parametrize("observed", [{"windowId": 8, "tabId": 77}, {"windowId": 7, "tabId": True}, "wrong"])
def test_never_offer_an_unverified_new_tab(desktop, observed):
    desktop.replies["open"] = UserError("new_tab_url_changed", "chrome_windows", observedTab=observed)
    result = desktop.run("go", URL, *ROUTE, "--new-tab", code=1)
    assert "tabId" not in result["data"] and "desktop" not in result["data"]
    assert not result["failure"]["replay"] and desktop.steps == ["open"]


def test_restarted_chrome_cannot_reuse_previous_window_for_recovery(desktop):
    desktop.replies["open"] = UserError("chrome_restarted", "chrome_windows")
    result = desktop.run("go", URL, *ROUTE, "--new-tab", code=1)
    assert result["failure"]["recovery"] == {
        "command": "br doctor --user --native",
        "action": "rediscover_chrome_windows",
    }
    assert "tabId" not in result["data"] and not result["failure"]["replay"]


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS JavaScript for Automation")
@pytest.mark.parametrize("scenario", ["redirect", "after_focus", "ambiguous", "replaced"])
def test_opening_changed_page_returns_only_a_unique_window_scoped_hint(user_browser, tmp_path, monkeypatch, scenario):
    # Shadow the OS APIs. Exercise the full CLI -> osascript -> error envelope path.
    fixture = r"""
    function run(argv) {
      const situation = 'SCENARIO';
      const delay=()=>{}, ObjC={import:()=>{}}, $={NSRunningApplication:{
        runningApplicationsWithBundleIdentifier:()=>({count:1, firstObject:{
          processIdentifier:123,launchDate:{timeIntervalSince1970:2},terminated:false
        }})
      }};
      const destination='https://other.test/private?secret=hidden';
      let added=[], activated=false, writes=0, observed=0;
      const tabs=()=>[];
      tabs.id=()=>{
        if (situation==='replaced' && added.length && ++observed>1) added=['76'];
        return ['71',...added];
      };
      tabs.byId=id=>({id:()=>id,url:()=>situation==='after_focus' && !activated ?
        'https://example.test/' : destination});
      tabs.push=()=>{
        if (++writes!==1) throw Error('replayed');
        added=situation==='ambiguous' ? ['75','76'] : ['75'];
      };
      const w={id:()=> '7',mode:()=> 'normal',minimized:()=>false,tabs,activeTab:{id:()=> '75'}};
      const windows=()=>[w];
      windows[0]=w;
      windows.byId=id=>id==='7'?w:undefined;
      const Application=()=>({windows,running:()=>true,Tab:x=>x,frontmost:()=>activated,activate(){
        if(situation!=='after_focus') throw Error('unexpected activation');
        activated=true;
      }});
      const dispatch=(()=>{ /* DRIVER */ return run; })();
      return dispatch(argv);
    }
    """
    driver = tmp_path / "fixture.js"
    driver.write_text(fixture.replace("SCENARIO", scenario).replace("/* DRIVER */", native._DRIVER.read_text()))
    monkeypatch.setattr(native, "_DRIVER", driver)
    result = user_browser.run("go", URL, *ROUTE, "--new-tab", "--allow-domains", "example.test", code=1)
    failure, data = result["failure"], result["data"]
    assert not failure["replay"] and "desktop" not in data and "other.test" not in json.dumps(result)
    assert shlex.split(failure["recovery"]["command"]) == ["br", "tabs", *ROUTE, "--allow-domains=example.test"]
    if scenario in {"ambiguous", "replaced"}:
        assert failure["error_class"] == "ambiguous_tab" and "tabId" not in data
    else:
        assert failure["error_class"] == "new_tab_url_changed"
        assert data["windowId"] == 7 and data["tabId"] == 75
        assert failure["recovery"]["action"] == "verify_new_tab"


def test_go_focus_or_explicit_new_tab_never_navigates_an_existing_tab(desktop):
    selected = desktop.run("go", URL, *ROUTE, "--tab", "71", "--active")["data"]
    assert selected["front"] and selected["tabId"] == 71 and not selected["opened"]
    assert selected["desktop"] == {"windowId": 7, "tabId": 71, "app": "com.google.Chrome"}
    opened = desktop.run("go", URL.rstrip("/"), *ROUTE, "--new-tab")["data"]
    assert opened["opened"] and opened["tabId"] == 75
    assert desktop.steps == ["focus", "open"]
    assert not _use_runtime(["go", URL, *ROUTE, "--new-tab"])
    desktop.replies["focus"] = {"windowId": 8, "tabId": 71, "front": True, "opened": False}
    failed = desktop.run("go", URL, *ROUTE, "--active", "--tab", "71", code=1)
    assert failed["failure"]["error_class"] == "focus_unconfirmed"
    desktop.replies["open"] = UserError("chrome_window_unconfirmed", "chrome_windows")
    failed = desktop.run("go", URL, *ROUTE, "--new-tab", code=1)
    assert failed["failure"]["replay"] is False and desktop.steps == ["focus", "open", "focus", "open"]
    assert "desktop" not in failed["data"]


@pytest.mark.parametrize(
    "args",
    [
        ["setup", "--native", "--connect", "all"],
        ["setup", "--native", "--desktop"],
        ["doctor", "--native"],
        ["doctor", "--user", "--native", "--profile", "Default"],
        ["tabs", "--user", "--native"],
        ["tabs", "--user", "--window", "7"],
        ["tabs", *ROUTE, "--port", "9999"],
        ["tabs", *ROUTE, "--label", "agent"],
        ["tabs", "--user", "--native", "--window=0"],
        ["go", URL, *ROUTE, "--active"],
        ["go", URL, *ROUTE, "--tab", "71"],
        ["go", URL, *ROUTE, "--active", "--tab", "71", "--allow-user-navigation"],
        ["go", URL, *ROUTE, "--new-tab", "--tab", "71"],
        ["go", URL, *ROUTE, "--new-tab", "--context", "new"],
        ["go", "javascript:1", *ROUTE, "--new-tab"],
        ["go", "https://user@example.test", *ROUTE, "--new-tab"],
        ["go", "https://example.test:99999/", *ROUTE, "--new-tab"],
    ],
)
def test_native_rejects_mixed_or_ambiguous_routes_before_any_call(desktop, args):
    result = desktop.run(*args, code=2)
    assert result["failure"]["error_class"] == "invalid_args" and not desktop.steps


def test_schema_routes_and_domain_policy(desktop):
    assert desktop.run("schema")["data"]["userChrome"]["native"]["setup"] == "br setup --native"
    for name in ("go", "tabs", "list-tabs", "doctor"):
        assert "--native" in desktop.run("schema", name)["data"]["user"]["native"]["options"]
    assert "native" not in desktop.run("schema", "eval")["data"]["user"]
    denied = desktop.run("go", URL, *ROUTE, "--new-tab", "--allow-domains", "different.test", code=1)
    assert denied["failure"]["error_class"] == "policy_violation" and not desktop.steps


def test_extension_discovery_links_to_native_without_implicit_switch(user_browser, monkeypatch):
    from agent_browser import web_facade

    monkeypatch.setattr(web_facade.sys, "platform", "darwin")
    monkeypatch.setattr(native, "_events", lambda *a, **kw: pytest.fail("no automatic change of transport"))
    user_browser.profiles = []
    result = user_browser.run("doctor", "--user", code=1)
    assert result["data"]["nativeWindowCheck"] == "br doctor --user --native"
    assert result["failure"]["error_class"] == "no_profile"


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS JavaScript for Automation")
def test_apple_events_against_synthetic_windows_and_profile_changes():
    # Exercise the shipped JXA with in-memory windows. Never bind to a desktop application.
    fixture = r"""
    function run() {
      const delay = () => {};
      const dispatch = (() => { /* NATIVE */ return nativeAction; })();
      const url='https://example.test/', other='https://other.test/', probe='http://127.0.0.1:12345/probe';
      let activated=0, closed=0, opened=0, appFront=false, race=false, focusMoves=0;
      const list=[];
      function makeWindow(id,mode,rows) {
        const entries=[];
        function item(n,address) {
          let current=address;
          return {id:()=>String(n),title:()=>String(n),
              get url(){return ()=>current;},set url(value){current=value;},
              close(){closed++;entries.splice(entries.findIndex(t=>Number(t.id())===n),1);}};
        }
        for (const r of rows) entries.push(item(r[0],r[1]));
        let selected=entries[0];
        const tabs=()=>entries.slice();
        tabs.id=()=>entries.map(t=>t.id());
        tabs.byId=s=>entries.find(t=>t.id()===s);
        tabs.push=o=>{opened++;selected=item(88,o.url);entries.push(selected);if (race) entries.push(item(89,url));};
        const w={id:()=>String(id),mode:()=>mode,minimized:()=>false,tabs,
          get activeTab(){return selected;},set activeTabIndex(i){selected=entries[i-1];},
          set index(i){focusMoves++;list.splice(list.indexOf(w),1);list.unshift(w);}};
        list.push(w);
        return w;
      }
      const a=makeWindow(1,'normal',[[11,url]]), b=makeWindow(2,'normal',[[21,other],[22,url]]);
      makeWindow(3,'incognito',[[31,url],[32,probe]]);
      const windows=()=>list.slice();
      windows.byId=s=>list.find(w=>w.id()===s);
      Object.defineProperty(windows,'0',{get:()=>list[0]});
      const chrome={windows,Tab:o=>o,activate(){activated++;appFront=true;},frontmost:()=>appFront};
      const send = (action,windowId,tabId,address=url,previous=0) =>
        dispatch(chrome,{action,windowId,tabId,url:address,previous},'11:22');
      const before=send('snapshot'), wrongWindow=send('focus',2,11), wrongUrl=send('focus',2,21);
      const privateWindow=send('tabs',3), hiddenMarker=send('marker',0,0,probe);
      const focus=send('focus',2,22), selected=Number(b.activeTab.id());
      const openedTab=send('open',2,0,probe), marker=send('marker',0,0,probe);
      const stale=send('cleanup',2,88,other,22), cleanup=send('cleanup',2,88,probe,22);
      const restored=Number(b.activeTab.id());
      const c=makeWindow(4,'normal',[[41,probe]]);
      const single=send('cleanup',4,41,probe), remaining=c.activeTab.url();
      const minimized=makeWindow(5,'normal',[[51,url]]);
      minimized.minimized=()=>true;
      const skipped=send('open',5,0,url);
      race=true;
      const collision=send('open',1,0,url);
      return JSON.stringify({before,wrongWindow,wrongUrl,privateWindow,hiddenMarker,focus,selected,
        openedTab,marker,stale,cleanup,restored,single,remaining,skipped,collision,activated,closed,opened,focusMoves});
    }
    """
    reply = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-"],
        input=fixture.replace("/* NATIVE */", native._DRIVER.read_text()),
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    observed = json.loads(reply.stdout)
    assert observed["before"]["previousIds"] == [11, 21, 22]
    assert observed["wrongWindow"]["error"] == observed["wrongUrl"]["error"] == "tab_or_url_changed"
    assert observed["privateWindow"]["error"] == "chrome_window_changed"
    assert observed["hiddenMarker"]["error"] == "probe_missing"
    assert observed["focus"]["front"] and observed["selected"] == observed["restored"] == 22
    assert observed["openedTab"]["opened"] and observed["marker"] == {"tabId": 88, "windowId": 2}
    assert observed["stale"]["error"] == "probe_changed" and observed["cleanup"]["cleared"]
    assert observed["single"]["cleared"] and observed["remaining"] == "chrome://newtab/"
    assert observed["skipped"]["error"] == "chrome_window_changed"
    assert observed["collision"]["error"] == "ambiguous_tab"
    assert observed["activated"] == observed["opened"] == 2
    assert observed["focusMoves"] == observed["closed"] == 1
