"""Public discovery, explicit selection and visibility are operational contracts."""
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
    monkeypatch.setattr(page, "select_tab", lambda port, target_id: {
        "ok": target_id == "B", "lease": lease, "tab": {"id": target_id}})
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
def test_instance_visibility(flags, visible, monkeypatch):
    seen = []
    monkeypatch.setattr(instances, "instance_up", lambda **kw: seen.append(kw["visible"]) or {"ok": True})
    args = build_parser().parse_args(["instance-up", "--name", "sample", *flags])
    assert instance_cmds.cmd_instance_up(args) == 0
    assert seen == [visible]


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


@pytest.mark.parametrize("argv", [["go", "--label=", "about:blank"], ["eval", "--tab=", "1"],
                                  ["web", "--label", "missing", "read"]])
def test_bad_route_never_dispatches(argv, monkeypatch):
    monkeypatch.setattr(state, "migrate_legacy_state", lambda: pytest.fail("unexpected dispatch"))
    assert cli.main(argv) == 2


def test_navigation_rejects_download_and_waits_for_new_loader(monkeypatch):
    results = iter([{"isDownload": True}, {"loaderId": "new"},
                    {"frameTree": {"frame": {"loaderId": "old"}}}, {"frameTree": {"frame": {"loaderId": "new"}}}])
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
def test_web_failure_preserves_state(sub, monkeypatch, capsys):
    from agent_browser import web_facade as web

    monkeypatch.setattr(web, "_profile", lambda: {"id": "test", "ok": True})
    monkeypatch.setattr(web, "_state_load", lambda: {"tabId": 3})
    monkeypatch.setattr(web, "_state_save", lambda _: pytest.fail("unexpected reset"))
    monkeypatch.setattr(web, "_ctx", lambda *args: (3, "x"))
    monkeypatch.setattr(web, "_op", lambda *args: {"isError": True})
    assert web.cmd_web(build_parser().parse_args(["web", sub])) != 0
    assert not json.loads(capsys.readouterr().out)["ok"]
