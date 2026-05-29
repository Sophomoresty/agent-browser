"""Zhihu (知乎) adapter — answer/article extraction via API."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class ZhihuAdapter(AdapterBase):
    domain = "zhihu.com"
    domain_patterns = ["*.zhihu.com", "zhihu.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract answer content, author, upvotes",
                params={},
                requires_auth=True,
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")

        answer_id = self._extract_answer_id(url)
        if answer_id:
            return self._extract_answer(answer_id)

        article_id = self._extract_article_id(url)
        if article_id:
            return self._extract_article(article_id)

        return AdapterResult(ok=False, error="cannot extract answer or article ID from URL")

    def _extract_answer_id(self, url: str) -> str | None:
        match = re.search(r"/answer/(\d+)", url)
        return match.group(1) if match else None

    def _extract_article_id(self, url: str) -> str | None:
        match = re.search(r"/p/(\d+)", url)
        return match.group(1) if match else None

    def _extract_answer(self, answer_id: str) -> AdapterResult:
        api_url = f"https://www.zhihu.com/api/v4/answers/{answer_id}"
        params = "?include=content,voteup_count,author"
        try:
            data = self._http_json(api_url + params)
            content = data.get("content", "")
            # Strip HTML tags for preview
            text = re.sub(r"<[^>]+>", "", content)
            preview = text[:500].strip()
            if len(text) > 500:
                preview += "..."
            return AdapterResult(
                ok=True,
                data={
                    "content_preview": preview,
                    "author": data.get("author", {}).get("name", ""),
                    "upvotes": data.get("voteup_count", 0),
                    "answer_id": answer_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _extract_article(self, article_id: str) -> AdapterResult:
        api_url = f"https://www.zhihu.com/api/v4/articles/{article_id}"
        try:
            data = self._http_json(api_url)
            content = data.get("content", "")
            text = re.sub(r"<[^>]+>", "", content)
            preview = text[:500].strip()
            if len(text) > 500:
                preview += "..."
            return AdapterResult(
                ok=True,
                data={
                    "title": data.get("title", ""),
                    "content_preview": preview,
                    "author": data.get("author", {}).get("name", ""),
                    "upvotes": data.get("voteup_count", 0),
                    "article_id": article_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.zhihu.com/api/v4/explore/recommendations")
            return resp.status_code in (200, 401, 403)
        except Exception:
            return False
