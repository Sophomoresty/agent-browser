"""Tests for facade_net jsh routing honesty: a backend failure must NOT be
reported as a clean/empty success, but a genuine empty capture should give an
actionable hint rather than a hard error. Covers the P1 fix."""

from __future__ import annotations

import argparse
import json
import subprocess

from agent_browser import facade_net


def _hook_args(pattern="*", agent=True):
    return argparse.Namespace(pattern=pattern, agent=agent, port=19222)


class _Proc:
    def __init__(self, stdout, returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


# --------------------------------------------------------------------------- _jsh_is_empty_capture


def test_empty_capture_detected_for_no_delta_zero_counts():
    data = {"ok": False, "error": "no_network_delta", "counts": {"network": 0, "cdpEvents": 0, "replayCandidates": 0, "storageCookies": 0}}
    assert facade_net._jsh_is_empty_capture(data) is True


def test_empty_capture_false_when_real_error():
    data = {"ok": False, "error": "bridge_disconnected", "counts": {"network": 5}}
    assert facade_net._jsh_is_empty_capture(data) is False


def test_empty_capture_false_when_counts_nonzero():
    data = {"ok": False, "error": "no_network_delta", "counts": {"network": 3, "cdpEvents": 0, "replayCandidates": 0, "storageCookies": 0}}
    assert facade_net._jsh_is_empty_capture(data) is False


def test_empty_capture_false_for_malformed_envelope_without_marker():
    # ok:false, zero counts, but NO error marker -> a malformed/real failure, not
    # an empty capture; must not be mistaken for benign empty (would fake success).
    data = {"ok": False, "counts": {"network": 0, "cdpEvents": 0, "replayCandidates": 0, "storageCookies": 0}}
    assert facade_net._jsh_is_empty_capture(data) is False


# --------------------------------------------------------------------------- cmd_hook honesty


def _patch_tab(monkeypatch):
    monkeypatch.setattr(facade_net, "ensure_tab", lambda port: {"ok": True, "tab": {"id": "T1"}})
    monkeypatch.setattr(
        facade_net,
        "target_ownership",
        lambda target_id, owner, port=None: {
            "ok": True,
            "targetId": target_id,
            "lease": {"leaseId": "LEASE-1", "owner": owner},
        },
    )
    monkeypatch.setattr(
        facade_net.cdp,
        "eval_tab",
        lambda *a, **k: {"ok": True, "response": {"result": {"result": {"value": "https://x/"}}}},
    )


def test_hook_backend_failure_is_error_not_fake_success(monkeypatch, capsys):
    _patch_tab(monkeypatch)
    envelope = json.dumps({"ok": False, "error": "bridge_disconnected", "counts": {"network": 0}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc(envelope, returncode=1))
    code = facade_net.cmd_hook(_hook_args("api"))
    out = capsys.readouterr().out
    assert code != 0
    assert "failed" in out and "bridge_disconnected" in out
    assert "hook activated" not in out  # never the old fake-success string


def test_hook_empty_capture_gives_hint_not_error(monkeypatch, capsys):
    _patch_tab(monkeypatch)
    envelope = json.dumps({"ok": False, "error": "no_network_delta", "counts": {"network": 0, "cdpEvents": 0, "replayCandidates": 0, "storageCookies": 0}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc(envelope, returncode=1))
    code = facade_net.cmd_hook(_hook_args("api"))
    out = capsys.readouterr().out
    assert code == 0
    assert "No requests matching" in out and "Try interacting" in out


def test_hook_non_json_nonzero_is_error(monkeypatch, capsys):
    _patch_tab(monkeypatch)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc("Traceback: boom", returncode=1, stderr="boom"))
    code = facade_net.cmd_hook(_hook_args("api"))
    out = capsys.readouterr().out
    assert code != 0 and "failed" in out
    assert "hook activated" not in out


def test_hook_success_reports_count(monkeypatch, capsys):
    _patch_tab(monkeypatch)
    envelope = json.dumps({"ok": True, "counts": {"network": 4}, "target": {"url": "https://x/"}, "artifact": "/tmp/a.json"})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc(envelope, returncode=0))
    code = facade_net.cmd_hook(_hook_args("api"))
    out = capsys.readouterr().out
    assert code == 0 and "Captured 4 requests" in out


def test_hook_passes_bound_session_target_lease_and_port(monkeypatch):
    _patch_tab(monkeypatch)
    captured = {}

    def run(args, **kwargs):
        captured["args"] = args
        return _Proc(json.dumps({"ok": True, "counts": {"network": 0}, "target": {"url": "https://x/"}}))

    monkeypatch.setattr(subprocess, "run", run)
    facade_net.cmd_hook(_hook_args("api"))
    args = captured["args"]
    assert args[args.index("--target-id") + 1] == "T1"
    assert args[args.index("--lease-id") + 1] == "LEASE-1"
    assert args[args.index("--port") + 1] == "19222"
    assert "--session-id" in args


def test_hook_unwraps_jsh_v1_envelope(monkeypatch, capsys):
    _patch_tab(monkeypatch)
    envelope = json.dumps(
        {
            "ok": True,
            "schema": "jsh.envelope.v1",
            "data": {
                "counts": {"network": 3},
                "target": {"url": "https://x/"},
                "artifact": "/tmp/capture",
            },
        }
    )
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: _Proc(envelope))
    code = facade_net.cmd_hook(_hook_args("api"))
    output = capsys.readouterr().out
    assert code == 0
    assert "Captured 3 requests" in output
    assert "/tmp/capture" in output


def test_empty_jsh_v1_envelope_is_detected():
    payload = {
        "ok": False,
        "schema": "jsh.envelope.v1",
        "data": {
            "error": "no_network_delta",
            "counts": {"network": 0, "cdpEvents": 0, "replayCandidates": 0, "storageCookies": 0},
        },
    }
    assert facade_net._jsh_is_empty_capture(payload) is True
