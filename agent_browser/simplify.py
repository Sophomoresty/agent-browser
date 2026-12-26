"""DOM simplification — reduce page content to agent-friendly minimal structure."""

from __future__ import annotations

import re
from html.parser import HTMLParser

_VOID = frozenset(
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]
)
_REMOVE_TAGS = frozenset(
    ["script", "style", "svg", "noscript", "iframe", "template", "link", "meta", "head", "comment"]
)

_SEMANTIC_TAGS = frozenset(
    [
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "a",
        "button",
        "input",
        "select",
        "textarea",
        "img",
        "table",
        "tr",
        "td",
        "th",
        "ul",
        "ol",
        "li",
        "nav",
        "main",
        "article",
        "section",
        "form",
        "label",
        "video",
        "audio",
        "source",
        "figcaption",
        "blockquote",
        "code",
        "pre",
    ]
)

_KEEP_ATTRS = frozenset(
    [
        "href",
        "src",
        "alt",
        "placeholder",
        "aria-label",
        "role",
        "type",
        "name",
        "value",
        "action",
        "method",
        "title",
        "data-e2e",
        "data-testid",
    ]
)


class _SimplifyParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._output: list[str] = []
        self._skip_stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        attr_dict = dict(attrs)
        style = re.sub(r"\s+", "", attr_dict.get("style") or "").lower()
        if (
            self._skip_stack
            or tag_lower in _REMOVE_TAGS
            or attr_dict.get("aria-hidden") == "true"
            or "hidden" in attr_dict
            or "display:none" in style
            or "visibility:hidden" in style
        ):
            # Void tags such as meta or input never receive a closing tag.
            if tag_lower not in _VOID:
                self._skip_stack.append(tag_lower)
            return
        if tag_lower not in _SEMANTIC_TAGS:
            return

        filtered_attrs = []
        sensitive = tag_lower == "input" and (attr_dict.get("type") or "").lower() in {"password", "hidden"}
        for key, val in attrs:
            if sensitive and key == "value":
                continue
            if key in _KEEP_ATTRS and val:
                filtered_attrs.append(f'{key}="{val}"')

        attr_str = " " + " ".join(filtered_attrs) if filtered_attrs else ""
        self._output.append(f"<{tag_lower}{attr_str}>")

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower in _VOID:
            return
        if self._skip_stack:
            if tag_lower == self._skip_stack[-1]:
                self._skip_stack.pop()
            return

        if tag_lower in _SEMANTIC_TAGS:
            self._output.append(f"</{tag_lower}>")

    def handle_data(self, data):
        if self._skip_stack:
            return
        text = data.strip()
        if text:
            text = re.sub(r"\s+", " ", text)
            if len(text) > 200:
                text = text[:200] + "..."
            self._output.append(text)

    def get_result(self) -> str:
        return "\n".join(line for line in self._output if line.strip())


def simplify_html(html: str) -> str:
    parser = _SimplifyParser()
    parser.feed(html)
    return parser.get_result()


def estimate_token_reduction(original: str, simplified: str) -> float:
    orig_len = len(original)
    simp_len = len(simplified)
    if orig_len == 0:
        return 0.0
    return 1.0 - (simp_len / orig_len)
