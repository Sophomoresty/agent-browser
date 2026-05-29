"""Unit tests for the `eval` page-context JS command (facade.cmd_eval).

Stubs cdp.eval_tab so no live browser is needed. Verifies the single-execution
design: static mode selection (expression vs body), no double execution, native
exceptionDetails (no sentinel), and honest reporting of no-return / errors.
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


# --------------------------------------------------------------------------- mode selection


def test_expression_mode_for_bare_expr():
    assert facade._looks_like_statements("1+1") is False
    assert facade._looks_like_statements("await fetch('/').then(r=>r.status)") is False
    # semicolon inside a string must NOT trigger body mode
    assert facade._looks_like_statements("'a;b'.length") is False
    assert facade._looks_like_statements("({a:1})") is False


def test_body_mode_for_statements():
    assert facade._looks_like_statements("const x=1; return x") is True
    assert facade._looks_like_statements("return 5") is True
    assert facade._looks_like_statements("throw new Error('x')") is True
    assert facade._looks_like_statements("let y = await f(); return y") is True


def test_single_execution_no_double_run(monkeypatch, capsys):
    calls = []

    def fake_eval(port, tid, wrapped, timeout=20):
        calls.append(wrapped)
        return _resp(
            exception={"exception": {"className": "ReferenceError", "description": "ReferenceError: x is not defined"}}
        )

    monkeypatch.setattr(facade.cdp, "eval_tab", fake_eval)
    facade.cmd_eval(_args("sideEffect()"))
    out = capsys.readouterr().out.strip()
    # exactly one CDP call: a runtime error must NOT trigger a retry (no double exec)
    assert len(calls) == 1
    assert "ReferenceError" in out


def test_expression_value(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value=2))
    code = facade.cmd_eval(_args("1+1"))
    assert code == 0 and capsys.readouterr().out.strip() == "2"


def test_async_value_passthrough(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value={"status": 200, "ok": True}))
    facade.cmd_eval(_args("await fetch('/').then(r=>({status:r.status,ok:r.ok}))"))
    assert '"status": 200' in capsys.readouterr().out


def test_user_value_with_evalError_key_not_mistaken_for_error(monkeypatch, capsys):
    # A legit user value that happens to contain __evalError must pass through as data.
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value={"__evalError": "real data"}))
    code = facade.cmd_eval(_args("({__evalError:'real data'})"))
    out = capsys.readouterr().out.strip()
    assert code == 0 and "real data" in out and "eval error" not in out


def test_runtime_error_surfaces_via_exceptiondetails(monkeypatch, capsys):
    monkeypatch.setattr(
        facade.cdp,
        "eval_tab",
        lambda *a, **k: _resp(
            exception={"exception": {"className": "ReferenceError", "description": "ReferenceError: x is not defined"}}
        ),
    )
    facade.cmd_eval(_args("x()"))
    out = capsys.readouterr().out.strip()
    assert "ReferenceError" in out and "eval error" in out


def test_body_no_return_is_honest_not_silent_null(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value=None))
    facade.cmd_eval(_args("const x=1;"))
    out = capsys.readouterr().out.strip()
    assert "no return value" in out


def test_cdp_failure_surfaces(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: {"ok": False, "error": "tab_not_found"})
    facade.cmd_eval(_args("1+1"))
    out = capsys.readouterr().out.strip()
    assert "eval error" in out and "tab_not_found" in out


def test_empty_expression_rejected(capsys):
    facade.cmd_eval(_args("   "))
    assert "empty expression" in capsys.readouterr().out
