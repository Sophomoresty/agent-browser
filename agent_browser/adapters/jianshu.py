"""Jianshu (简书) adapter — article extraction via page scraping."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class JianshuAdapter(AdapterBase):
    domain = "jianshu.com"
    domain_patterns = ["*.jianshu.com", "jianshu.com"]
    auth_mode = AuthMode.PUBLIC
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract article title, author, word count, likes",
                params={},
                requires_auth=False,
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")

        slug = self._extract_slug(url)
        if not slug:
            return AdapterResult(ok=False, error="cannot extract article slug from URL")

        return self._extract(url, slug)

    def _extract_slug(self, url: str) -> str | None:
        match = re.search(r"/p/([a-zA-Z0-9]+)", url)
        return match.group(1) if match else None

    def _extract(self, url: str, slug: str) -> AdapterResult:
        api_url = f"https://www.jianshu.com/asimov/p/{slug}"
        headers = {"Accept": "application/json"}
        try:
            data = self._http_json(api_url, headers=headers)
            return AdapterResult(
                ok=True,
                data={
                    "title": data.get("public_title", "") or data.get("title", ""),
                    "author": data.get("user", {}).get("nickname", ""),
                    "word_count": data.get("wordage", 0) or data.get("word_count", 0),
                    "likes": data.get("likes_count", 0) or data.get("total_likes_count", 0),
                    "slug": slug,
                },
            )
        except Exception:
            pass

        # Fallback: scrape HTML
        try:
            resp = self._http_get(url)
            html = resp.text
            title = self._re_extract(r"<title[^>]*>([^<]+)</title>", html, "")
            title = title.replace(" - 简书", "").strip()
            author = self._re_extract(r'"nickname":"([^"]+)"', html, "")
            word_count = self._re_extract(r'"wordage":(\d+)', html, "0")
            likes = self._re_extract(r'"likes_count":(\d+)', html, "0")
            return AdapterResult(
                ok=True,
                data={
                    "title": title,
                    "author": author,
                    "word_count": int(word_count),
                    "likes": int(likes),
                    "slug": slug,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _re_extract(self, pattern: str, text: str, default: str) -> str:
        match = re.search(pattern, text)
        return match.group(1) if match else default

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.jianshu.com/")
            return resp.status_code == 200
        except Exception:
            return False
