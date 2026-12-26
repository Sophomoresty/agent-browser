"""Unit tests for the `eval` page-context JS command (facade_eval.cmd_eval).

Stubs cdp.eval_tab so no live browser is needed. Verifies the single-execution
design: static mode selection (expression vs body), no double execution, native
exceptionDetails (no sentinel), and honest reporting of no-return / errors.
"""

from __future__ import annotations

import argparse
import json

import pytest

from agent_browser import facade_eval as facade


def _args(expression):
    return argparse.Namespace(expression=expression, timeout=20.0, port=19222)


def _out(capsys):
    return json.loads(capsys.readouterr().out)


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
    out = _out(capsys)
    # exactly one CDP call: a runtime error must NOT trigger a retry (no double exec)
    assert len(calls) == 1
    assert out["ok"] is False and "ReferenceError" in out["data"]["error"]


def test_expression_value(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value=2))
    code = facade.cmd_eval(_args("1+1"))
    out = _out(capsys)
    assert code == 0 and out["ok"] is True and out["data"]["value"] == 2


def test_async_value_passthrough(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value={"status": 200, "ok": True}))
    facade.cmd_eval(_args("await fetch('/').then(r=>({status:r.status,ok:r.ok}))"))
    assert _out(capsys)["data"]["value"] == {"status": 200, "ok": True}


def test_user_value_with_evalError_key_not_mistaken_for_error(monkeypatch, capsys):
    # A legit user value that happens to contain __evalError must pass through as data.
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value={"__evalError": "real data"}))
    code = facade.cmd_eval(_args("({__evalError:'real data'})"))
    out = _out(capsys)
    assert code == 0 and out["ok"] is True and out["data"]["value"] == {"__evalError": "real data"}


def test_runtime_error_surfaces_via_exceptiondetails(monkeypatch, capsys):
    monkeypatch.setattr(
        facade.cdp,
        "eval_tab",
        lambda *a, **k: _resp(
            exception={"exception": {"className": "ReferenceError", "description": "ReferenceError: x is not defined"}}
        ),
    )
    code = facade.cmd_eval(_args("x()"))
    out = _out(capsys)
    assert code != 0 and out["ok"] is False
    assert "ReferenceError" in out["data"]["error"]


def test_body_no_return_is_honest_not_silent_null(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value=None))
    facade.cmd_eval(_args("const x=1;"))
    out = _out(capsys)
    # body mode without a return: value is null and bodyMode says why, it is not an error
    assert out["ok"] is True and out["data"]["value"] is None
    assert out["data"]["bodyMode"] is True and "error" not in out["data"]


def test_cdp_failure_surfaces(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: {"ok": False, "error": "tab_not_found"})
    code = facade.cmd_eval(_args("1+1"))
    out = _out(capsys)
    assert code != 0 and out["ok"] is False and "tab_not_found" in out["data"]["error"]


def test_empty_expression_rejected(capsys):
    code = facade.cmd_eval(_args(" "))
    out = _out(capsys)
    assert code != 0 and out["ok"] is False and out["summary"] == "empty expression"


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
    out = _out(capsys)
    assert out["data"]["value"] == {"a": 1, "b": 2} and "bodyMode" not in out["data"]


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
    err = _out(capsys)["data"]["error"]
    assert "couldn't be returned by value" in err and "serializable" in err


def test_output_has_no_duplicate_or_null_fields(monkeypatch, capsys):
    monkeypatch.setattr(facade.cdp, "eval_tab", lambda *a, **k: _resp(value=2))
    facade.cmd_eval(_args("1+1"))
    out = _out(capsys)
    assert set(out) == {"ok", "schema", "phase", "summary", "data"}
    assert out["data"] == {"value": 2}
