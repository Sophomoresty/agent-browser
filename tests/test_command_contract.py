"""Public discovery, explicit selection and visibility are operational contracts."""

import argparse
import json

import pytest

from agent_browser import auto_recover, cdp, cli, instances, state
from agent_browser.commands import instance_cmds, page, tabs
from agent_browser.parser import build_parser, command_surface, subcommands


def test_schema_has_real_commands_and_aliases():
    commands, aliases = command_surface()
    assert "web read" in commands and "web release" in commands
    assert "target verify" not in commands
    assert "tabs" in aliases["list-tabs"]
    for command in commands:
        leaf = build_parser()
        for word in command.split():
            leaf = subcommands(leaf)[word]
        assert callable(leaf.get_default("func"))


@pytest.mark.parametrize("command", ["help", "version", "schema"])
def test_discovery_does_not_initialize_state(command, monkeypatch, capsys):
    monkeypatch.setattr(state, "migrate_legacy_state", lambda: pytest.fail("unexpected state write"))
    assert cli.main([command]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


def test_pinned_navigation_only_uses_verified_target(monkeypatch):
    monkeypatch.setattr(auto_recover, "ensure_bridge", lambda port: {"ok": True})
    lease = {"targetId": "B", "leaseId": "L", "port": 1}
    monkeypatch.setattr(
        page, "select_tab", lambda port, target_id: {"ok": target_id == "B", "lease": lease, "tab": {"id": target_id}}
    )
    monkeypatch.setattr(state, "touch_lease", lambda *args: lease)
    calls = []
    monkeypatch.setattr(cdp, "navigate_tab", lambda port, tid, url: calls.append(tid) or {"ok": True})
    assert auto_recover.ensure_tab(1, target_id="B", url="about:blank")["ok"]
    assert not auto_recover.ensure_tab(1, target_id="other", url="about:blank")["ok"]
    assert not auto_recover.ensure_tab(1, target_id="B", new_tab=True)["ok"]
    monkeypatch.setattr(state, "touch_lease", lambda *args: None)
    assert not auto_recover.ensure_tab(1, target_id="B", url="about:blank")["ok"]
    assert calls == ["B"]


def test_tabs_fails_closed_for_unknown_instance(monkeypatch, capsys):
    monkeypatch.setattr(instances, "load_instances", lambda: {})
    monkeypatch.setattr(cdp, "tabs", lambda port: pytest.fail("must not fall through to managed"))
    args = build_parser().parse_args(["tabs", "--label", "absent"])
    assert tabs.cmd_list_tabs(args) != 0
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "unknown_label"


@pytest.mark.parametrize("flags,visible", [([], True), (["--hidden"], False), (["--visible"], True)])
def test_instance_visibility(flags, visible, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(instances, "instance_up", lambda **kw: seen.append(kw["visible"]) or {"ok": True})
    args = build_parser().parse_args(["instance-up", "--name", "sample", *flags])
    assert instance_cmds.cmd_instance_up(args) == 0
    assert seen == [visible]
    cleanup = json.loads(capsys.readouterr().out)["data"]["cleanup"]
    assert cleanup["command"] == "br instance-down --name sample"
    assert cleanup["verify"] == "br instance-list" and cleanup["profileRetained"]


def test_tabs_distinguishes_transport_failure_from_empty(monkeypatch, capsys):
    monkeypatch.setattr(cdp, "tab_snapshot", lambda port: None)
    assert tabs.cmd_list_tabs(build_parser().parse_args(["tabs"])) != 0
    assert json.loads(capsys.readouterr().out)["failure"]["error_class"] == "tab_list_unavailable"


@pytest.mark.parametrize("visible", [True, False])
def test_window_failure_preserves_visibility_preference(monkeypatch, visible):
    from agent_browser import bridge

    monkeypatch.setattr(bridge, "_windows_extension_dir", lambda: {})
    monkeypatch.setattr(bridge, "chrome_launch_diagnostics", lambda port: {"visibleMode": True})
    monkeypatch.setattr(bridge, "extension_port_unhealthy", lambda port: False)
    monkeypatch.setattr(bridge.proxy_state, "get_proxy", lambda: None)
    monkeypatch.setattr(cdp, "version", lambda port: {"Browser": "fake"})
    monkeypatch.setattr(state, "read_bridge_state", lambda: {"user_visible": not visible})
    monkeypatch.setattr(bridge, "write_bridge_state", lambda x: pytest.fail("must preserve previous state"))
    monkeypatch.setattr(bridge, "set_chrome_visible", lambda *a, **kw: {"ok": False})
    assert not bridge.ensure_bridge(1, visible=visible)["ok"]


def test_failed_visibility_still_schedules_cleanup_for_new_browser(monkeypatch):
    from agent_browser import bridge, bridge_reaper

    calls = []
    versions = iter([None, None, {"Browser": "test"}, {"Browser": "test"}])
    monkeypatch.setattr(cdp, "version", lambda port: next(versions))
    monkeypatch.setattr(cdp, "tabs", lambda port: [])
    monkeypatch.setattr(bridge, "_windows_extension_dir", lambda: {})
    monkeypatch.setattr(bridge, "_prune_startup_tabs", lambda *a: None)
    monkeypatch.setattr(bridge, "IS_DARWIN", True)
    monkeypatch.setattr(bridge, "extension_port_unhealthy", lambda port: False)
    monkeypatch.setattr(bridge.proxy_state, "get_proxy", lambda: None)
    monkeypatch.setattr(bridge, "launch_chrome", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(bridge, "start_shim", lambda *a: {"ok": True})
    monkeypatch.setattr(bridge, "set_chrome_visible", lambda *a, **kw: {"ok": False})
    monkeypatch.setattr(bridge_reaper, "schedule", lambda *a: calls.append(a))
    assert bridge.ensure_bridge(7772, chrome_port=7771, visible=False)["error"] == "visibility_failed"
    assert calls == [(7771, 7772)]


@pytest.mark.parametrize(
    "argv", [["go", "--label=", "about:blank"], ["eval", "--tab=", "1"], ["web", "--label", "missing", "read"]]
)
def test_bad_route_never_dispatches(argv, monkeypatch):
    monkeypatch.setattr(state, "migrate_legacy_state", lambda: pytest.fail("unexpected dispatch"))
    assert cli.main(argv) == 2


def test_navigation_rejects_download_and_waits_for_new_loader(monkeypatch):
    results = iter(
        [
            {"isDownload": True},
            {"loaderId": "new"},
            {"frameTree": {"frame": {"loaderId": "old"}}},
            {"frameTree": {"frame": {"loaderId": "new"}}},
        ]
    )
    monkeypatch.setattr(cdp, "tab_cdp_call", lambda *a, **kw: {"ok": True, "response": {"result": next(results)}})
    assert not cdp.navigate_tab(1, "A", "about:blank")["ok"]
    assert cdp.navigate_tab(1, "A", "about:blank")["ok"]
    assert not list(results)


def test_gc_does_not_retarget_a_stale_action(monkeypatch):
    from agent_browser import target_lifecycle as tl

    ref = {"targetId": "A"}
    monkeypatch.setattr(auto_recover, "ensure_bridge", lambda port: {"ok": True})
    monkeypatch.setattr(auto_recover, "_adopt_owned_popups", lambda port: [])
    monkeypatch.setattr(state, "read_refs", lambda **kw: ref)
    monkeypatch.setattr(tl, "gc_orphan_leases", lambda *a, **kw: ref.clear() or {"ok": True})
    monkeypatch.setattr(tl, "target_ownership", lambda *a: {"ok": False})
    monkeypatch.setattr(tl, "current_session_lease", lambda port: pytest.fail("unexpected fallback to B"))
    assert auto_recover.ensure_tab(1)["error"] == "sticky_target_not_owned"


@pytest.mark.parametrize("sub", ["read", "release"])
def test_web_failure_preserves_state(sub, user_browser):
    from agent_browser import state_db

    client = user_browser
    client.acquire()
    client.replies["release" if sub == "release" else "snapshot"] = {"isError": True}
    out = client.run("web", sub, code=1)
    assert out["failure"]["error_class"] == "bridge_failed"
    assert state_db.user_state()["profiles"]["p"]["7"]["created"]


def test_default_reuse_does_not_unhide_existing_chrome(monkeypatch):
    from agent_browser import bridge, bridge_reaper

    # A fake endpoint must never start a real worker on the user's managed port.
    scheduled = []
    monkeypatch.setattr(bridge_reaper, "schedule", lambda *ports: scheduled.append(ports))
    monkeypatch.setattr(bridge, "_windows_extension_dir", lambda: {})
    monkeypatch.setattr(bridge, "chrome_launch_diagnostics", lambda port: {"visibleMode": True})
    monkeypatch.setattr(bridge, "extension_port_unhealthy", lambda port: False)
    monkeypatch.setattr(bridge.proxy_state, "get_proxy", lambda: None)
    monkeypatch.setattr(cdp, "version", lambda port: {"Browser": "fake"})
    monkeypatch.setattr(state, "read_bridge_state", lambda: {"user_visible": False})
    monkeypatch.setattr(bridge, "write_bridge_state", lambda x: None)
    monkeypatch.setattr(bridge, "set_chrome_visible", lambda *a, **kw: pytest.fail("unexpected activation"))
    assert bridge.ensure_bridge(1)["user_visible"] is False
    assert scheduled == [(bridge.CHROME_PORT, 1)]


def test_no_foreground_fallback_after_unconfirmed_create(monkeypatch):
    from agent_browser import browser_context

    seen = []

    def unconfirmed(self, method, **params):
        seen.append((method, params))
        raise browser_context.ContextError("context_cdp_unconfirmed")

    monkeypatch.setattr(browser_context, "endpoint", lambda port: "/devtools/browser/lab")
    monkeypatch.setattr(browser_context.Browser, "__init__", lambda *a: None)
    monkeypatch.setattr(browser_context.Browser, "call", unconfirmed)
    monkeypatch.setattr(browser_context.Browser, "close", lambda self: None)
    monkeypatch.setattr(cdp.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("foreground fallback"))
    assert not cdp.new_tab(1)["ok"]
    assert seen == [("Target.createTarget", {"url": "about:blank", "background": True, "focus": False, "_timeout": 8})]


def test_instance_launch_has_no_status_page_or_proxy_in_url(monkeypatch, tmp_path):
    from agent_browser import bridge

    monkeypatch.setattr(instances, "HOME", tmp_path)
    monkeypatch.setattr(bridge, "find_chrome_binary", lambda: tmp_path / "chrome")
    argv = []
    monkeypatch.setattr(bridge, "posix_spawn_chrome", lambda app, args: argv.extend(args))
    monkeypatch.setattr(
        cdp,
        "wait_version",
        lambda *a, **kw: {
            "Browser": "mock",
            "webSocketDebuggerUrl": "ws://127.0.0.1:19231/devtools/browser/new",
        },
    )
    monkeypatch.setattr(bridge, "_load_unpacked_via_cdp", lambda *a, **kw: [{"ok": True}])
    monkeypatch.setattr(bridge, "set_extension_health", lambda *a, **kw: None)
    monkeypatch.setattr(instances, "save_instances", lambda entries: None)
    result = instances._instance_up_darwin(
        name="sample",
        port=19231,
        proxy="http://127.0.0.1:7890",
        visible=True,
        stealth=False,
        instances={},
        ext_dest=tmp_path,
        ext_path=str(tmp_path),
    )
    assert result["ok"]
    assert "--no-startup-window" in argv
    assert not any(x.startswith(("data:", "about:")) for x in argv)
    assert "--proxy-server=http://127.0.0.1:7890" in argv
    assert [arg for arg in argv if arg.startswith("--load-extension=")] == [f"--load-extension={tmp_path}"]


def test_concurrent_instances_publish_distinct_ports(tmp_path, monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(instances, "INSTANCES_FILE", tmp_path / "instances.json")
    monkeypatch.setattr(instances, "IS_DARWIN", True)
    monkeypatch.setattr(instances.bridge_reaper, "schedule_instances", lambda: None)
    monkeypatch.setattr(instances.bridge_reaper, "STATE_DIR", tmp_path)
    monkeypatch.setattr(instances.cdp, "version", lambda port: None)
    monkeypatch.setattr(instances, "prepare_instance_extension", lambda *_: (tmp_path, str(tmp_path)))

    def launch(name, port, instances, **kwargs):
        from agent_browser.instances import save_instances

        time.sleep(0.05)
        instances[name] = {"port": port}
        save_instances(instances)
        return {"ok": True, "port": port}

    monkeypatch.setattr(instances, "_instance_up_darwin", launch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(instances.instance_up, ["alpha", "beta"]))
    assert len({r["port"] for r in results}) == 2
    assert set(instances.load_instances()) == {"alpha", "beta"}


def test_broken_registry_is_not_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "instances.json"
    monkeypatch.setattr(instances, "INSTANCES_FILE", path)
    path.write_text("{")
    with pytest.raises(ValueError):
        instances.instance_up("sample")
    assert path.read_text() == "{"


def test_instance_route_rejects_a_reused_port_and_checks_legacy_profile(monkeypatch):
    from agent_browser.facade_common import resolve_command_port

    entry = {"port": 19233, "profile": "alpha", "browser_id": "/devtools/browser/original"}
    monkeypatch.setattr(instances, "IS_DARWIN", True)
    monkeypatch.setattr(instances, "load_instances", lambda: {"alpha": entry})
    monkeypatch.setattr(
        instances.cdp,
        "version",
        lambda port: {
            "Browser": "Chrome",
            "webSocketDebuggerUrl": "ws://127.0.0.1:19233/devtools/browser/replaced",
        },
    )
    monkeypatch.setattr(
        instances.bridge, "chrome_launch_diagnostics", lambda p: {"commandLine": "--user-data-dir=alpha"}
    )
    monkeypatch.setattr(instances, "_has_context_lease", lambda p: False)
    monkeypatch.setattr(instances.bridge, "_terminate_stale_managed_chrome", lambda p: pytest.fail("wrong process"))
    assert resolve_command_port(argparse.Namespace(label="alpha"))["error_class"] == "instance_not_running"
    assert instances.instance_down("alpha")["error"] == "instance_profile_mismatch"
    assert not instances.instance_list()["instances"][0]["alive"]
    entry["browser_id"] = "/devtools/browser/replaced"
    assert instances.running_port_for_label("alpha") == 19233
    del entry["browser_id"]
    assert instances.running_port_for_label("alpha") == 19233
    entry["profile"] = "alp"
    assert instances.running_port_for_label("alpha") is None


def test_instance_down_does_not_stop_a_reassigned_port(monkeypatch):
    monkeypatch.setattr(instances, "IS_DARWIN", True)
    monkeypatch.setattr(instances, "load_instances", lambda: {"alpha": {"port": 19233, "profile": "alpha"}})
    monkeypatch.setattr(instances.cdp, "version", lambda port: {"Browser": "Chrome"})
    monkeypatch.setattr(
        instances.bridge, "chrome_launch_diagnostics", lambda port: {"commandLine": "--user-data-dir=beta"}
    )
    monkeypatch.setattr(instances.bridge, "_terminate_stale_managed_chrome", lambda port: pytest.fail("wrong process"))
    assert instances.instance_down("alpha")["error"] == "instance_profile_mismatch"
