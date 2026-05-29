"""Unit tests for simplify module — no Chrome needed."""
import pytest
from agent_browser.simplify import simplify_html, simplify_refs, estimate_token_reduction


class TestSimplifyHtml:
    def test_removes_script(self):
        html = "<body><p>Hello</p><script>alert(1)</script></body>"
        result = simplify_html(html)
        assert "Hello" in result
        assert "alert" not in result

    def test_removes_style(self):
        html = "<body><h1>Title</h1><style>body{color:red}</style></body>"
        result = simplify_html(html)
        assert "Title" in result
        assert "color" not in result

    def test_removes_hidden_aria(self):
        html = '<body><p>Visible</p><div aria-hidden="true"><span>Hidden</span></div><p>After</p></body>'
        result = simplify_html(html)
        assert "Visible" in result
        assert "After" in result
        assert "Hidden" not in result

    def test_removes_display_none(self):
        html = '<body><p>Show</p><div style="display:none"><p>Nope</p></div><p>Also show</p></body>'
        result = simplify_html(html)
        assert "Show" in result
        assert "Also show" in result
        assert "Nope" not in result

    def test_keeps_semantic_tags(self):
        html = "<body><h1>Title</h1><p>Para</p><a href='x'>Link</a></body>"
        result = simplify_html(html)
        assert "<h1>" in result
        assert "<p>" in result
        assert "<a" in result

    def test_keeps_important_attrs(self):
        html = '<body><a href="https://example.com" class="btn" id="x">Click</a></body>'
        result = simplify_html(html)
        assert 'href="https://example.com"' in result
        assert "class" not in result
        assert "id=" not in result

    def test_strips_non_semantic_wrappers(self):
        html = "<body><div><div><p>Deep</p></div></div></body>"
        result = simplify_html(html)
        assert "<p>" in result
        assert "<div" not in result

    def test_nested_hidden_elements(self):
        html = '<div aria-hidden="true"><div><p>Deep hidden</p></div></div><p>Visible</p>'
        result = simplify_html(html)
        assert "Visible" in result
        assert "Deep hidden" not in result

    def test_multiple_hidden_regions(self):
        html = '<p>A</p><div hidden><p>B</p></div><p>C</p><div aria-hidden="true"><p>D</p></div><p>E</p>'
        result = simplify_html(html)
        assert "A" in result and "C" in result and "E" in result
        assert "B" not in result and "D" not in result

    def test_truncates_long_text(self):
        html = f"<body><p>{'x' * 500}</p></body>"
        result = simplify_html(html)
        assert "..." in result
        assert len(result) < 300


class TestSimplifyRefs:
    def test_filters_interactive(self):
        refs = [
            {"tag": "a", "href": "/page"},
            {"tag": "div"},
            {"tag": "button"},
            {"tag": "span"},
            {"tag": "input"},
        ]
        result = simplify_refs(refs)
        assert len(result) == 3

    def test_max_refs(self):
        refs = [{"tag": "button"} for _ in range(100)]
        result = simplify_refs(refs, max_refs=10)
        assert len(result) == 10


class TestTokenReduction:
    def test_reduction_ratio(self):
        original = "<html>" + "<div>" * 100 + "<p>Content</p>" + "</div>" * 100 + "</html>"
        simplified = simplify_html(original)
        reduction = estimate_token_reduction(original, simplified)
        assert reduction > 0.5

    def test_empty_original(self):
        assert estimate_token_reduction("", "") == 0.0
