"""Unit tests for the `eval` page-context JS command (facade.cmd_eval).

Stubs cdp.eval_tab so no live browser is needed; verifies expression mode,
statement-body fallback on SyntaxError, async value passthrough, and error surfacing.
"""

from __future__ import annotations

import argparse

import pytest

from agent_browser import facade


def _args(expression, agent=True):
    return argparse.Namespace(expression=expression, timeout=20.0, agent=agent, port=19222)


@pytest.fixture(autouse=True)
def _stub_tab(monkeypatch):
    monkeypatch.setattr(facade, "ensure_tab", lambda port: {"ok": True, "tab": {"id": "T1"}})


def _resp(value=None, exception=None):
    rr = {"result": {"value": value}}
    if exception is not None:
        rr["exceptionDetails"] = exception
    return {"ok": True, "response": {"result": rr}}


def test_expression_mode_returns_value(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value=2))
    code = facade.cmd_eval(_args("1+1"))
    out = capsys.readouterr().out.strip()
    assert code == 0 and out == "2"


def test_async_value_passthrough(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value={"status": 200, "ok": True}))
    facade.cmd_eval(_args("await fetch('/').then(r=>({status:r.status,ok:r.ok}))"))
    out = capsys.readouterr().out.strip()
    assert '"status": 200' in out


def test_statement_body_fallback_on_syntaxerror(monkeypatch, capsys):
    calls = []

    def fake_eval(port, tid, wrapped, timeout=20):
        calls.append(wrapped)
        # First (expression) attempt: SyntaxError. Second (body) attempt: value.
        if len(calls) == 1:
            return _resp(
                exception={
                    "exception": {"className": "SyntaxError", "description": "SyntaxError: Unexpected token 'return'"}
                }
            )
        return _resp(value={"len": 5})

    monkeypatch.setattr(facade.cdp, "eval_tab", fake_eval)
    code = facade.cmd_eval(_args("const t = await (await fetch('/')).text(); return {len: t.length};"))
    out = capsys.readouterr().out.strip()
    assert code == 0 and len(calls) == 2 and '"len": 5' in out


def test_runtime_error_surfaces(monkeypatch, capsys):
    monkeypatch.setattr(
        facade.cdp,
        "eval_tab",
        lambda *a, **k: _resp(
            exception={"exception": {"className": "ReferenceError", "description": "ReferenceError: x is not defined"}}
        ),
    )
    code = facade.cmd_eval(_args("x()"))
    out = capsys.readouterr().out.strip()
    assert code != 0 or "eval error" in out
    assert "ReferenceError" in out


def test_evalerror_payload_surfaces(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value={"__evalError": "TypeError: boom"}))
    facade.cmd_eval(_args("bad"))
    out = capsys.readouterr().out.strip()
    assert "eval error" in out and "TypeError: boom" in out


def test_empty_expression_rejected(capsys):
    facade.cmd_eval(_args("   "))
    out = capsys.readouterr().out.strip()
    assert "empty expression" in out
