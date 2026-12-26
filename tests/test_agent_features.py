"""Tests for agent capability features: inline screenshot, do --batch, wait idle."""

from __future__ import annotations

import argparse
import base64
import json

import pytest

from agent_browser import facade_common, facade_do
from agent_browser.commands import screenshot as shot

# --------------------------------------------------------------------------- do --batch


def _do_args(batch=None, ref=None, action="click", value=None):
    return argparse.Namespace(batch=batch, ref=ref, action=action, value=value, port=19222)


@pytest.fixture
def _stub_do(monkeypatch):
    monkeypatch.setattr(facade_do, "ensure_tab", lambda port: {"ok": True, "tab": {"id": "T1"}})
    monkeypatch.setattr(
        facade_do,
        "read_refs",
        lambda **k: {"targetId": "T1", "snapshotId": "doc/1", "refs": [{"ref": "@e1"}, {"ref": "@e2"}]},
    )
    monkeypatch.setattr(facade_do, "append_event", lambda *a, **k: None)


def test_do_batch_runs_all_steps(_stub_do, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(
        facade_do,
        "_execute_do",
        lambda port, tid, obj, action, val: calls.append((action, val)) or {"ok": True, "tag": "a"},
    )
    facade_do.cmd_do(_do_args(batch='[{"ref":"@e1","action":"click"},{"ref":"@e2","action":"fill","value":"x"}]'))
    out = capsys.readouterr().out
    assert calls == [("click", None), ("fill", "x")] and "2/2 ok" in out


def test_do_batch_stops_on_failure(_stub_do, monkeypatch, capsys):
    monkeypatch.setattr(facade_do, "_execute_do", lambda port, tid, obj, action, val: {"ok": False, "error": "boom"})
    facade_do.cmd_do(_do_args(batch='[{"ref":"@e1","action":"click"},{"ref":"@e2","action":"click"}]'))
    out = capsys.readouterr().out
    assert "0/2 ok" in out  # second step not attempted after first fails


def test_do_batch_continue_on_error(_stub_do, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(
        facade_do, "_execute_do", lambda port, tid, obj, action, val: seen.append(action) or {"ok": False, "error": "x"}
    )
    facade_do.cmd_do(
        _do_args(batch='[{"ref":"@e1","action":"click","continueOnError":true},{"ref":"@e2","action":"click"}]')
    )
    assert len(seen) == 2  # both attempted despite first failing


def test_do_batch_invalid_json(_stub_do, capsys):
    facade_do.cmd_do(_do_args(batch="{not json"))
    assert "invalid --batch JSON" in capsys.readouterr().out


def test_do_batch_bad_ref(_stub_do, monkeypatch, capsys):
    monkeypatch.setattr(facade_do, "_execute_do", lambda *a: {"ok": True})
    facade_do.cmd_do(_do_args(batch='[{"ref":"@e99","action":"click"}]'))
    assert "ref not found" in capsys.readouterr().out


# --------------------------------------------------------------------------- wait idle


def test_network_idle_true_when_quiet(monkeypatch):
    monkeypatch.setattr(
        facade_common.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {"result": {"value": json.dumps({"inflight": 0, "quietMs": 2000, "readyState": "complete"})}}
            },
        },
    )
    import time

    assert facade_common._network_idle(1, "T1", quiet_needed=0.6, deadline=time.time() + 5) is True


def test_network_idle_false_when_inflight(monkeypatch):
    monkeypatch.setattr(
        facade_common.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {"result": {"value": json.dumps({"inflight": 2, "quietMs": 2000, "readyState": "complete"})}}
            },
        },
    )
    import time

    assert facade_common._network_idle(1, "T1", quiet_needed=0.6, deadline=time.time() + 1) is False


# --------------------------------------------------------------------------- inline screenshot


def _shot_args(inline=True, inline_max=1500000):
    return argparse.Namespace(
        inline=inline,
        inline_max_bytes=inline_max,
        port=19222,
        url=None,
        target_id=None,
        annotate=False,
        full_page=False,
        output="/tmp/_t.png",
        timeout=15.0,
    )


@pytest.fixture
def _stub_shot(monkeypatch, tmp_path):
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 200).decode()
    monkeypatch.setattr(
        shot,
        "select_tab",
        lambda port, url=None, target_id=None: {"ok": True, "tab": {"id": "T1", "url": "https://x/"}},
    )
    monkeypatch.setattr(shot.cdp, "tab_cdp_call", lambda *a, **k: {"response": {"result": {"data": png}}})


def test_inline_returns_data_uri(_stub_shot, capsys):
    code = shot.cmd_screenshot(_shot_args(inline=True))
    out = capsys.readouterr().out
    assert code == 0 and "data:image/png;base64," in out


def test_inline_overflow_falls_back_to_path(_stub_shot, capsys):
    code = shot.cmd_screenshot(_shot_args(inline=True, inline_max=10))
    raw = capsys.readouterr().out
    out = json.loads(raw)
    assert code == 0 and out["ok"] is True
    assert "inline skipped: too large" in out["summary"] and "data:image/png" not in raw
    assert out["artifacts"][0]["kind"] == "screenshot"
