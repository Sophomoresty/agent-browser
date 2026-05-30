"""Unit tests for the `eval` page-context JS command (facade_eval.cmd_eval).

Stubs cdp.eval_tab so no live browser is needed. Verifies the single-execution
design: static mode selection (expression vs body), no double execution, native
exceptionDetails (no sentinel), and honest reporting of no-return / errors.
"""

from __future__ import annotations

import argparse

import pytest

from agent_browser import facade_eval as facade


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


# --------------------------------------------------------------------------- return/throw heuristic (P1 regression)


def test_expr_with_return_word_in_string_is_not_body():
    # words "return"/"throw" inside strings/calls must NOT force body mode
    assert facade._looks_like_statements('"please return this"') is False
    assert facade._looks_like_statements('document.title.includes("return")') is False
    assert facade._looks_like_statements('qs(".throwaway").length') is False
    assert facade._looks_like_statements("(()=>{return 1})()") is False  # return is nested, not top-level


def test_real_statement_bodies_detected():
    assert facade._looks_like_statements("return 42") is True
    assert facade._looks_like_statements("const x=1; return x") is True
    assert facade._looks_like_statements("throw new Error('x')") is True
    assert facade._looks_like_statements("let y=await f(); return y") is True


def test_top_level_semicolon_detection():
    assert facade._has_top_level_semicolon("a=1; b=2") is True
    assert facade._has_top_level_semicolon('"a;b"') is False  # semicolon in string
    assert facade._has_top_level_semicolon("f(a; b)") is False  # inside parens
    assert facade._has_top_level_semicolon("x=1;") is False  # trailing only, nothing after


def test_iife_with_return_returns_value(monkeypatch, capsys):
    # the P1 case: IIFE containing return must run as expression and keep its value
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value={"a": 1, "b": 2}))
    facade.cmd_eval(_args("(()=>{return {a:1,b:2}})()"))
    out = capsys.readouterr().out.strip()
    assert '"a": 1' in out and "no return value" not in out


def test_eval_error_clarifies_non_serializable(monkeypatch, capsys):
    monkeypatch.setattr(
        facade.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": False,
            "response": {"error": {"code": -32000, "message": "Object couldn't be returned by value"}},
        },
    )
    facade.cmd_eval(_args('Symbol("x")'))
    out = capsys.readouterr().out.strip()
    assert "couldn't be returned by value" in out and "serializable" in out
