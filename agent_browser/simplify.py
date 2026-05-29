"""DOM simplification — reduce page content to agent-friendly minimal structure."""

from __future__ import annotations

import re
from html.parser import HTMLParser

_REMOVE_TAGS = frozenset(
    [
        "script",
        "style",
        "svg",
        "noscript",
        "iframe",
        "template",
        "link",
        "meta",
        "head",
        "comment",
    ]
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
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        if tag_lower in _REMOVE_TAGS:
            self._skip_stack.append(tag_lower)
            return
        if self._skip_stack:
            self._skip_stack.append(tag_lower)
            return

        attr_dict = dict(attrs)
        if attr_dict.get("aria-hidden") == "true" or attr_dict.get("hidden") is not None:
            self._skip_stack.append(tag_lower)
            return
        if "display:none" in attr_dict.get("style", "") or "visibility:hidden" in attr_dict.get("style", ""):
            self._skip_stack.append(tag_lower)
            return

        if tag_lower not in _SEMANTIC_TAGS:
            self._depth += 1
            return

        filtered_attrs = []
        for key, val in attrs:
            if key in _KEEP_ATTRS and val:
                filtered_attrs.append(f'{key}="{val}"')

        attr_str = " " + " ".join(filtered_attrs) if filtered_attrs else ""
        self._output.append(f"<{tag_lower}{attr_str}>")
        self._depth += 1

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if self._skip_stack:
            self._skip_stack.pop()
            return

        if tag_lower in _SEMANTIC_TAGS:
            self._output.append(f"</{tag_lower}>")
        self._depth = max(0, self._depth - 1)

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
    accel = _try_accel(html)
    if accel is not None:
        return accel
    parser = _SimplifyParser()
    parser.feed(html)
    return parser.get_result()


def _try_accel(html: str) -> str | None:
    from agent_browser.accel_client import get_accel

    client = get_accel()
    if not client.is_available():
        return None
    result = client.dom_simplify(html)
    if result.get("ok"):
        return result.get("simplified")
    return None


def simplify_refs(refs: list[dict], *, max_refs: int = 40) -> list[dict]:
    """Filter refs to only interactive/semantic elements."""
    interactive_tags = {"a", "button", "input", "select", "textarea", "video", "audio"}
    result = []
    for ref in refs:
        tag = ref.get("tag", "").lower()
        if tag in interactive_tags or ref.get("href") or ref.get("src"):
            result.append(ref)
        if len(result) >= max_refs:
            break
    return result


def estimate_token_reduction(original: str, simplified: str) -> float:
    orig_len = len(original)
    simp_len = len(simplified)
    if orig_len == 0:
        return 0.0
    return 1.0 - (simp_len / orig_len)
