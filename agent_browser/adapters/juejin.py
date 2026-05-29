"""Juejin (掘金) adapter — article extraction via content API."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class JuejinAdapter(AdapterBase):
    domain = "juejin.cn"
    domain_patterns = ["*.juejin.cn", "juejin.cn"]
    auth_mode = AuthMode.COOKIE
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract article title, author, likes, views",
                params={},
                requires_auth=True,
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")

        article_id = self._extract_article_id(url)
        if not article_id:
            return AdapterResult(ok=False, error="cannot extract article ID from URL")

        return self._extract(article_id)

    def _extract_article_id(self, url: str) -> str | None:
        match = re.search(r"/post/(\d+)", url)
        return match.group(1) if match else None

    def _extract(self, article_id: str) -> AdapterResult:
        import httpx

        api_url = "https://api.juejin.cn/content_api/v1/article/detail"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0",
            "Content-Type": "application/json",
            "Referer": "https://juejin.cn/",
        }
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())

        payload = {"article_id": article_id}

        try:
            with httpx.Client(timeout=15, follow_redirects=True) as client:
                resp = client.post(api_url, json=payload, headers=headers)
                resp.raise_for_status()
                body = resp.json()

            data = body.get("data", {})
            article_info = data.get("article_info", {})
            author_info = data.get("author_user_info", {})

            return AdapterResult(
                ok=True,
                data={
                    "title": article_info.get("title", ""),
                    "author": author_info.get("user_name", ""),
                    "likes": int(article_info.get("digg_count", 0)),
                    "views": int(article_info.get("view_count", 0)),
                    "article_id": article_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://juejin.cn/")
            return resp.status_code == 200
        except Exception:
            return False
