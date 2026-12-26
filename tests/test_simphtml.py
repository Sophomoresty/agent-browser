"""Tests for the simphtml Python post-processing and snapshot orchestration.

The injected JS (window.__ab_simphtml) needs a live browser, so these cover the
deterministic Python layer: attribute whitelist / URL truncation, token-budget
truncation, and the simphtml_snapshot envelope (with _eval_simphtml stubbed)."""

from __future__ import annotations

from agent_browser import simphtml

# --------------------------------------------------------------------------- optimize_html_for_tokens


def test_optimize_drops_script_style_and_event_handlers():
    html = '<div class="c" style="color:red" onclick="x()"><script>bad()</script><span>hi</span></div>'
    out = simphtml.optimize_html_for_tokens(html)
    assert "script" not in out and "bad()" not in out
    assert "onclick" not in out and "style" not in out
    assert '<span>hi</span>' in out and 'class="c"' in out


def test_optimize_truncates_long_urls():
    html = '<a href="https://example.com/a/very/long/path/exceeding/thirty/characters">x</a>'
    out = simphtml.optimize_html_for_tokens(html)
    assert "__link__" in out and "very/long" not in out


def test_optimize_collapses_long_src_and_data_uri():
    html = '<img src="data:image/png;base64,AAAABBBBCCCC"><img src="https://cdn.example.com/very/long/image/url.png">'
    out = simphtml.optimize_html_for_tokens(html)
    assert "__img__" in out and "__url__" in out and "base64" not in out


def test_optimize_drops_data_v_keeps_short_data_attr():
    html = '<div data-vabc="1" data-id="short" data-blob="this-is-a-long-data-value-over-twenty">x</div>'
    out = simphtml.optimize_html_for_tokens(html)
    assert "data-vabc" not in out
    assert 'data-id="short"' in out
    assert "__data__" in out and "this-is-a-long" not in out


def test_optimize_preserves_input_value_and_type():
    html = '<input type="text" value="hello" autocomplete="off" data-track="x">'
    out = simphtml.optimize_html_for_tokens(html)
    assert 'value="hello"' in out and 'type="text"' in out
    assert "autocomplete" not in out


def test_optimize_clears_svg_contents():
    html = '<div><svg width="10"><path d="M0 0 L10 10"/></svg>text</div>'
    out = simphtml.optimize_html_for_tokens(html)
    assert "<path" not in out and "M0 0" not in out
    assert "text" in out


def test_optimize_empty_input():
    assert simphtml.optimize_html_for_tokens("") == ""


# --------------------------------------------------------------------------- smart_truncate


def test_smart_truncate_under_budget_unchanged():
    html = "<div>short</div>"
    assert simphtml.smart_truncate(html, 1000) == html


def test_smart_truncate_over_budget_marks_and_shrinks():
    html = "<div>" + "x" * 1000 + "</div>"
    out = simphtml.smart_truncate(html, 200)
    assert len(out) <= 200
    assert "TRUNCATED" in out


def test_smart_truncate_does_not_sever_a_tag():
    # Budget lands in the middle of a tag; the cut must back off to a tag boundary
    # so the output never ends with a half-written `<div class="fo`.
    html = "<p>hi</p>" + "<div class=\"verylongclassname\">" * 50
    out = simphtml.smart_truncate(html, 60)
    head = out.split("<!--")[0]
    # no dangling '<' after the last '>' in the kept head
    assert head.rfind("<") <= head.rfind(">")


# --------------------------------------------------------------------------- simphtml_snapshot orchestration


def _stub_eval(monkeypatch, snapshot):
    monkeypatch.setattr(simphtml, "_eval_simphtml", lambda *a, **k: {"ok": True, "snapshot": snapshot})


def test_snapshot_returns_refs_and_optimized_html(monkeypatch):
    raw = {
        "ok": True,
        "url": "https://x/",
        "title": "T",
        "readyState": "complete",
        "refs": [
            {
                "ref": "@e1",
                "tag": "button",
                "text": "Submit",
                "cssSelector": "#submit",
                "occluded": False,
                "currentValue": None,
                "checked": None,
                "selectedOption": None,
            }
        ],
        "html": '<div onclick="x()"><button id="submit">Submit</button></div>',
        "text": "",
        "counts": {"refs": 1, "htmlLength": 50, "textLength": 0},
    }
    _stub_eval(monkeypatch, raw)
    result = simphtml.simphtml_snapshot(1, "T1", limit=80)
    assert result["ok"] is True
    snap = result["snapshot"]
    assert snap["refs"][0]["ref"] == "@e1"
    assert snap["refs"][0]["cssSelector"] == "#submit"
    assert snap["refs"][0]["occluded"] is False
    assert {"currentValue", "checked", "selectedOption"}.isdisjoint(snap["refs"][0])
    assert "onclick" not in snap["html"] # post-processed
    assert snap["counts"]["refs"] == 1


def test_snapshot_respects_limit(monkeypatch):
    refs = [{"ref": f"@e{i}", "tag": "a", "cssSelector": f".x{i}"} for i in range(1, 11)]
    _stub_eval(monkeypatch, {"ok": True, "url": "u", "title": "t", "refs": refs, "html": "", "text": "", "counts": {}})
    result = simphtml.simphtml_snapshot(1, "T1", limit=3)
    assert len(result["snapshot"]["refs"]) == 3


def test_snapshot_propagates_failure_honestly(monkeypatch):
    monkeypatch.setattr(simphtml, "_eval_simphtml", lambda *a, **k: {"ok": False, "error": "inject_failed"})
    result = simphtml.simphtml_snapshot(1, "T1")
    assert result["ok"] is False and result["error"] == "inject_failed"


def test_snapshot_surfaces_in_page_collection_errors(monkeypatch):
    # A crash in ref/html collection must be surfaced, not masked as an empty page.
    _stub_eval(
        monkeypatch,
        {
            "ok": True,
            "url": "u",
            "title": "t",
            "refs": [],
            "html": "",
            "text": "",
            "refsError": "boom in collectRefs",
            "htmlError": "boom in optHTML",
            "counts": {},
        },
    )
    result = simphtml.simphtml_snapshot(1, "T1")
    assert result["ok"] is True
    assert result["snapshot"]["refsError"] == "boom in collectRefs"
    assert result["snapshot"]["htmlError"] == "boom in optHTML"


def test_snapshot_truncates_oversized_html(monkeypatch):
    big = "<div>" + "y" * 50000 + "</div>"
    _stub_eval(
        monkeypatch,
        {"ok": True, "url": "u", "title": "t", "refs": [], "html": big, "text": "", "counts": {}},
    )
    result = simphtml.simphtml_snapshot(1, "T1", max_html_chars=10000)
    assert result["ok"] is True
    assert len(result["snapshot"]["html"]) <= 10000
    assert "TRUNCATED" in result["snapshot"]["html"]


# --------------------------------------------------------------------------- inject asset


def test_inject_js_present_and_self_contained():
    js = simphtml._load_inject_js()
    assert "window.__ab_simphtml" in js
    assert "collectRefs" in js and "cssSelector" in js and "occluded" in js
    assert "no_body" in js # body guard


def test_simplifiers_omit_sensitive_values_and_keep_normal_form_data():
    from agent_browser.simphtml import _clean_attrs
    from agent_browser.simplify import simplify_html

    for kind in ["PASSWORD", "Hidden", "text"]:
        attrs = [("value", "synthetic-value"), ("type", kind)]
        assert ("value" in dict(_clean_attrs("input", attrs))) == (kind == "text")
        html = f'<input value="synthetic-value" type="{kind}">'
        assert ("synthetic-value" in simplify_html(html)) == (kind == "text")
