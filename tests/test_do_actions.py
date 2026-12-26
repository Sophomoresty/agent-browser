"""Phase 2 action tests: upload/select/hover/check + --wait/--frame dispatch.

CDP is stubbed so no live browser is needed; tests assert the right CDP params
and the honest ok/fail envelopes (e.g. wait-for timeout -> ok:false)."""

from __future__ import annotations

import argparse

from agent_browser import do_actions, facade_do

# --------------------------------------------------------------------------- select


_bound = {"ref": "@e7", "token": "doc/1"}


def test_select_picks_option_by_text(monkeypatch):
    captured = {}

    def fake_eval(port, tid, script, timeout=10):
        captured["script"] = script
        return {
            "ok": True,
            "response": {
                "result": {
                    "result": {"value": {"ok": True, "action": "select", "tag": "select", "selectedOption": "Large"}}
                }
            },
        }

    monkeypatch.setattr(do_actions.cdp, "eval_tab", fake_eval)
    r = do_actions.do_select(1, "T1", _bound, "Large")
    assert r["ok"] is True and r["selectedOption"] == "Large"
    assert "@e7" in captured["script"] and "doc/1" in captured["script"] and "Large" in captured["script"]


def test_select_reports_missing_option(monkeypatch):
    monkeypatch.setattr(
        do_actions.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {"result": {"value": {"ok": False, "error": "option_not_found", "available": ["A", "B"]}}}
            },
        },
    )
    r = do_actions.do_select(1, "T1", _bound, "Nope")
    assert r["ok"] is False and r["error"] == "option_not_found"


# --------------------------------------------------------------------------- check


def test_check_clicks_when_unchecked(monkeypatch):
    monkeypatch.setattr(
        do_actions.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {
                "result": {
                    "result": {
                        "value": {"ok": True, "action": "check", "tag": "input", "wasChecked": False, "checked": True}
                    }
                }
            },
        },
    )
    r = do_actions.do_check(1, "T1", _bound)
    assert r["ok"] is True and r["checked"] is True and r["wasChecked"] is False


# --------------------------------------------------------------------------- hover


def test_hover_dispatches_mouse_move_at_center(monkeypatch):
    calls = []

    def fake_eval(port, tid, script, timeout=10):
        return {
            "ok": True,
            "response": {"result": {"result": {"value": {"ok": True, "x": 100.0, "y": 50.0, "tag": "a"}}}},
        }

    def fake_tab_cdp(port, tid, method, params, timeout=8.0):
        calls.append((method, params))
        return {"ok": True, "response": {}}

    monkeypatch.setattr(do_actions.cdp, "eval_tab", fake_eval)
    monkeypatch.setattr(do_actions.cdp, "tab_cdp_call", fake_tab_cdp)
    r = do_actions.do_hover(1, "T1", _bound)
    assert r["ok"] is True and r["x"] == 100 and r["y"] == 50
    assert calls[0][0] == "Input.dispatchMouseEvent"
    assert calls[0][1]["type"] == "mouseMoved" and calls[0][1]["x"] == 100.0 and calls[0][1]["y"] == 50.0


def test_hover_fails_when_element_gone(monkeypatch):
    monkeypatch.setattr(
        do_actions.cdp,
        "eval_tab",
        lambda *a, **k: {
            "ok": True,
            "response": {"result": {"result": {"value": {"ok": False, "error": "element_gone"}}}},
        },
    )
    r = do_actions.do_hover(1, "T1", _bound)
    assert r["ok"] is False and r["error"] == "element_gone"


# --------------------------------------------------------------------------- upload


def test_upload_reuses_set_file_input_files(monkeypatch):
    seen = {}

    def fake_set(port, tid, files, binding, timeout=15.0):
        seen["files"] = files
        seen["binding"] = binding
        return {"ok": True, "verify": {"files": [{"name": "a.pdf", "size": 10}]}}

    monkeypatch.setattr("agent_browser.uploads.set_file_input_files", fake_set)
    r = do_actions.do_upload(1, "T1", _bound, "/tmp/a.pdf")
    assert r["ok"] is True and r["files"] == ["a.pdf"]
    assert seen["files"] == ["/tmp/a.pdf"] and seen["binding"] == _bound


def test_upload_requires_path():
    r = do_actions.do_upload(1, "T1", _bound, "")
    assert r["ok"] is False and "file path" in r["error"]


def test_upload_propagates_failure(monkeypatch):
    monkeypatch.setattr(
        "agent_browser.uploads.set_file_input_files",
        lambda *a, **k: {"ok": False, "error": "file_input_not_found"},
    )
    r = do_actions.do_upload(1, "T1", _bound, "/tmp/a.pdf")
    assert r["ok"] is False and r["error"] == "file_input_not_found"


# --------------------------------------------------------------------------- wait-for


def test_wait_for_ref_true_when_appears(monkeypatch):
    monkeypatch.setattr(
        do_actions.cdp,
        "eval_tab",
        lambda *a, **k: {"ok": True, "response": {"result": {"result": {"value": True}}}},
    )
    assert do_actions.wait_for_ref(1, "T1", "#done", timeout=1.0) is True


def test_wait_for_ref_false_on_timeout(monkeypatch):
    monkeypatch.setattr(
        do_actions.cdp,
        "eval_tab",
        lambda *a, **k: {"ok": True, "response": {"result": {"result": {"value": False}}}},
    )
    assert do_actions.wait_for_ref(1, "T1", "#never", timeout=0.5) is False


# --------------------------------------------------------------------------- dispatch routing


def _refs():
    return [
        {"ref": "@e1", "tag": "select", "cssSelector": "#size"},
        {"ref": "@e2", "tag": "input", "cssSelector": "#file"},
    ]


def test_dispatch_routes_select(monkeypatch):
    called = {}
    monkeypatch.setattr(facade_do, "_execute_do", lambda *a, **k: {"ok": False, "error": "should_not_use_simple"})
    import agent_browser.do_actions as da

    def _sel(port, tid, css, val):
        called["select"] = (css, val)
        return {"ok": True, "action": "select"}

    monkeypatch.setattr(da, "do_select", _sel)
    r = facade_do._dispatch_action(1, "T1", _refs()[0], "select", "Large")
    assert r["ok"] is True and called["select"] == (_refs()[0], "Large")


def test_oopif_frame_uses_iframe_cdp_target(monkeypatch):
    evals = []

    from contextlib import nullcontext

    class Frame:
        def call(self, method, **kwargs):
            return {
                "DOM.getDocument": {"root": {"nodeId": 1}},
                "DOM.querySelector": {"nodeId": 2},
                "DOM.describeNode": {"node": {"frameId": "IFRAME"}},
            }[method]

    monkeypatch.setattr(do_actions.cdp, "page_connection", lambda port, tid: nullcontext(Frame()))

    def fake_eval(port, tid, expr, timeout=10):
        evals.append((tid, expr[:80]))
        return {
            "ok": True,
            "response": {"result": {"result": {"value": {"ok": True, "action": "fill", "tag": "input"}}}},
        }

    monkeypatch.setattr(do_actions.cdp, "eval_tab", fake_eval)
    monkeypatch.setattr(
        do_actions.cdp,
        "tabs",
        lambda port: [
            {"id": "PARENT", "type": "page", "url": "https://grok.com/plans"},
            {
                "id": "OTHER",
                "type": "iframe",
                "url": "https://js.stripe.com/v3/pay.html#hash",
            },
            {
                "id": "IFRAME",
                "type": "iframe",
                "url": "https://js.stripe.com/v3/pay.html#hash",
                "webSocketDebuggerUrl": "ws://127.0.0.1/iframe",
            },
        ],
    )
    r = do_actions.do_in_frame(1, "PARENT", 'iframe[title="安全支付输入框"]', "input#card", "fill", "4242")
    assert r.get("ok") is True
    assert r.get("via") == "oopif"
    assert r.get("frameTargetId") == "IFRAME"
    assert any(tid == "IFRAME" for tid, _ in evals)


def test_dispatch_routes_frame(monkeypatch):
    called = {}
    import agent_browser.do_actions as da

    def _frame(port, tid, frame, css, action, val):
        called["frame"] = (frame, css, action)
        return {"ok": True}

    monkeypatch.setattr(da, "do_in_frame", _frame)
    r = facade_do._dispatch_action(1, "T1", _refs()[0], "click", None, frame="iframe#app")
    assert r["ok"] is True and called["frame"] == ("iframe#app", "#size", "click")


def test_dispatch_simple_action_uses_execute_do(monkeypatch):
    monkeypatch.setattr(facade_do, "_execute_do", lambda port, tid, obj, action, value: {"ok": True, "via": "simple"})
    r = facade_do._dispatch_action(1, "T1", _refs()[0], "click", None)
    assert r["ok"] is True and r["via"] == "simple"


def test_dispatch_routes_upload(monkeypatch):
    called = {}
    import agent_browser.do_actions as da

    def _up(port, tid, css, val):
        called["upload"] = (css, val)
        return {"ok": True, "action": "upload"}

    monkeypatch.setattr(da, "do_upload", _up)
    r = facade_do._dispatch_action(1, "T1", _refs()[1], "upload", "/tmp/f")
    assert r["ok"] is True and called["upload"] == (_refs()[1], "/tmp/f")


def test_dispatch_routes_hover_and_check(monkeypatch):
    seen = []
    import agent_browser.do_actions as da

    monkeypatch.setattr(da, "do_hover", lambda port, tid, css: seen.append(("hover", css)) or {"ok": True})
    monkeypatch.setattr(da, "do_check", lambda port, tid, css: seen.append(("check", css)) or {"ok": True})
    facade_do._dispatch_action(1, "T1", _refs()[0], "hover", None)
    facade_do._dispatch_action(1, "T1", _refs()[1], "check", None)
    assert ("hover", _refs()[0]) in seen and ("check", _refs()[1]) in seen


def test_real_click_never_brings_tab_to_front(monkeypatch):
    from unittest.mock import Mock

    calls = []
    rect = {"ok": True, "x": 100.0, "y": 50.0, "tag": "button"}

    def dispatch(port, tid, prepare, method, events):
        assert "elementFromPoint" in prepare
        calls.append((tid, method, [event["type"] for event in events(rect)]))
        return rect

    monkeypatch.setattr(facade_do.cdp, "dispatch_input", dispatch)
    monkeypatch.setattr(facade_do.cdp, "tab_cdp_call", Mock(side_effect=AssertionError("unexpected activation")))
    assert facade_do._real_click(1, "T1", _bound)["ok"]
    assert calls == [("T1", "Input.dispatchMouseEvent", ["mouseMoved", "mousePressed", "mouseReleased"])]


def test_normalize_ref_action_accepts_third_positional_value():
    ref, action, value = facade_do._normalize_ref_action("@e1", "press", positional_value="Enter")
    assert (ref, action, value) == ("@e1", "press", "Enter")


def test_cmd_do_accepts_positional_value(monkeypatch):
    seen = {}

    monkeypatch.setattr(facade_do, "ensure_tab", lambda port: {"ok": True, "tab": {"id": "T1"}})
    monkeypatch.setattr(
        facade_do,
        "read_refs",
        lambda **k: {"targetId": "T1", "snapshotId": "doc/1", "refs": [{"ref": "@e1", "cssSelector": "#x"}]},
    )
    monkeypatch.setattr(
        facade_do, "_dispatch_action", lambda *a, **k: (seen.setdefault("called", True), {"ok": True})[1]
    )
    monkeypatch.setattr("agent_browser.monitor.start_monitor", lambda *a, **k: False)

    args = argparse.Namespace(
        ref="@e1",
        action="press",
        positional_value="Enter",
        value=None,
        batch=None,
        port=1,
        monitor=False,
        wait=None,
        frame=None,
    )
    code = facade_do.cmd_do(args)
    assert code == 0 and seen.get("called") is True


def test_wait_selector_checks_exact_ref(monkeypatch):
    from unittest.mock import Mock

    evaluated = Mock(return_value={"ok": True, "response": {"result": {"result": {"value": True}}}})
    monkeypatch.setattr(do_actions.cdp, "eval_tab", evaluated)
    assert do_actions.wait_for_ref(1, "T1", _bound)
    js = evaluated.call_args.args[2]
    assert "resolve" in js and "@e7" in js and "doc/1" in js and "querySelector" not in js


def test_wait_selector_without_previous_ref_uses_raw_css(monkeypatch):
    from unittest.mock import Mock

    evaluated = Mock(return_value={"ok": True, "response": {"result": {"result": {"value": True}}}})
    monkeypatch.setattr(do_actions.cdp, "eval_tab", evaluated)
    assert do_actions.wait_for_ref(1, "T1", "#new")
    assert 'document.querySelector("#new")' in evaluated.call_args.args[2]
