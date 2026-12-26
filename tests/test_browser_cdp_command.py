"""browser-cdp-command: routing by CDP domain, honest failures, parser wiring."""

from __future__ import annotations

import argparse
import json

import pytest

from agent_browser.commands import cdp_cmds, core
from agent_browser.config import BRIDGE_PORT, CHROME_PORT
from agent_browser.parser import build_parser
from agent_browser.retired import retired_command

OK_COOKIES = {'ok': True, 'response': {'id': 1, 'result': {'cookies': [{'name': 'sso'}]}}}


def _run(capsys, method, params='{}', port=BRIDGE_PORT, label=None):
    args = argparse.Namespace(
        method=method, params_json=params, port=port, timeout=5.0, label=label, tab=None, active=False
    )
    code = core.cmd_browser_cdp_command(args)
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def browser(monkeypatch):
    seen = {}

    def fake_version(port):
        seen['port'] = port
        return {'webSocketDebuggerUrl': 'ws://browser'}

    def fake_node(ws_url, method, params=None, timeout=10.0):
        seen['call'] = (ws_url, method, params)
        return seen.get('reply', OK_COOKIES)

    monkeypatch.setattr(cdp_cmds.cdp, 'version', fake_version)
    monkeypatch.setattr(cdp_cmds.cdp, 'node_cdp_call', fake_node)
    return seen


def test_browser_domain_goes_to_browser_endpoint_on_chrome_port(browser, capsys):
    code, out = _run(capsys, 'Storage.getCookies')
    assert code == 0 and out['ok'] is True
    assert browser['port'] == CHROME_PORT
    assert browser['call'] == ('ws://browser', 'Storage.getCookies', {})
    assert out['data']['scope'] == 'browser'
    assert out['data']['response']['result']['cookies'] == [{'name': 'sso'}]


def test_params_can_come_from_a_file(browser, capsys, tmp_path):
    path = tmp_path / 'params.json'
    path.write_text(json.dumps({'name': 'sso', 'domain': '.x.ai'}))
    code, _ = _run(capsys, 'Network.deleteCookies', params=str(path))
    assert code == 0
    assert browser['call'][2] == {'name': 'sso', 'domain': '.x.ai'}


@pytest.mark.parametrize('params', ['not json', '[1, 2]', '/nonexistent/params.json'])
def test_invalid_params_are_rejected_before_any_cdp_call(browser, capsys, params):
    code, out = _run(capsys, 'Storage.getCookies', params=params)
    assert code != 0 and out['failure']['error_class'] == 'invalid_args'
    assert 'call' not in browser


def test_cdp_error_is_a_failure_not_a_transport_success(browser, capsys):
    browser['reply'] = {'ok': True, 'response': {'id': 1, 'error': {'code': -32601, 'message': 'method not found'}}}
    code, out = _run(capsys, 'Network.noSuchMethod')
    assert code != 0 and out['ok'] is False
    assert out['failure']['error_class'] == 'cdp_error'
    assert 'method not found' in out['failure']['symptoms'][0]


def test_browser_not_reachable_reports_bridge_not_ready(monkeypatch, capsys):
    monkeypatch.setattr(cdp_cmds.cdp, 'version', lambda port: None)
    code, out = _run(capsys, 'Storage.getCookies')
    assert code != 0 and out['failure']['error_class'] == 'bridge_not_ready'


def test_page_domain_runs_on_the_session_tab(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(cdp_cmds, 'ensure_tab', lambda port: {'ok': True, 'tab': {'id': 'T1'}})

    def fake_tab(port, target_id, method, params=None, timeout=10.0):
        seen['call'] = (port, target_id, method, params)
        return {'ok': True, 'response': {'id': 1, 'result': {}}}

    monkeypatch.setattr(cdp_cmds.cdp, 'tab_cdp_call', fake_tab)
    code, out = _run(capsys, 'Emulation.setFocusEmulationEnabled', params=json.dumps({'enabled': True}))
    assert code == 0 and out['data']['scope'] == 'page'
    assert seen['call'] == (BRIDGE_PORT, 'T1', 'Emulation.setFocusEmulationEnabled', {'enabled': True})


def test_page_exception_details_are_a_failure(monkeypatch, capsys):
    monkeypatch.setattr(cdp_cmds, 'ensure_tab', lambda port: {'ok': True, 'tab': {'id': 'T1'}})
    reply = {
        'ok': True,
        'response': {
            'id': 1,
            'result': {'exceptionDetails': {'text': 'Uncaught', 'exception': {'description': 'ReferenceError: x'}}},
        },
    }
    monkeypatch.setattr(cdp_cmds.cdp, 'tab_cdp_call', lambda *a, **k: reply)
    code, out = _run(capsys, 'Runtime.evaluate', params=json.dumps({'expression': 'x'}))
    assert code != 0 and 'ReferenceError' in out['failure']['symptoms'][0]


def test_no_tab_is_a_failure(monkeypatch, capsys):
    monkeypatch.setattr(cdp_cmds, 'ensure_tab', lambda port: {'ok': False, 'error': 'bridge_not_ready'})
    monkeypatch.setattr(cdp_cmds.cdp, 'tab_cdp_call', lambda *a, **k: pytest.fail('must not run without a tab'))
    code, out = _run(capsys, 'Page.captureScreenshot', params=json.dumps({'format': 'png'}))
    assert code != 0 and out['ok'] is False


def test_unknown_label_fails_without_a_cdp_call(monkeypatch, capsys):
    monkeypatch.setattr('agent_browser.instances.load_instances', lambda: {})
    monkeypatch.setattr(cdp_cmds.cdp, 'version', lambda port: pytest.fail('must not probe chrome'))
    code, out = _run(capsys, 'Storage.getCookies', label='ghost')
    assert code != 0 and out['failure']['error_class'] == 'unknown_label'


def test_live_label_is_rejected(monkeypatch, capsys):
    monkeypatch.setattr('agent_browser.instances.load_instances', lambda: {})
    code, out = _run(capsys, 'Storage.getCookies', label='son')
    assert code != 0 and 'CDP-only' in out['summary']


def test_instance_label_uses_its_own_port(monkeypatch, browser, capsys):
    monkeypatch.setattr('agent_browser.instances.load_instances', lambda: {'us': {}})
    monkeypatch.setattr('agent_browser.instances.running_port_for_label', lambda label: 19231)
    code, out = _run(capsys, 'Storage.getCookies', label='us')
    assert code == 0 and browser['port'] == 19231


def test_parser_wiring_and_not_in_removed_table():
    args = build_parser().parse_args(
        ['browser-cdp-command', 'Storage.getCookies', '--params-json', '{}', '--label', 'us', '--timeout', '3']
    )
    assert args.func is core.cmd_browser_cdp_command
    assert (args.method, args.label, args.timeout) == ('Storage.getCookies', 'us', 3.0)
    assert retired_command('browser-cdp-command') is None
