"""Weibo adapter — post content extraction."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class WeiboAdapter(AdapterBase):
    domain = "weibo.com"
    domain_patterns = ["*.weibo.com", "weibo.com", "m.weibo.cn"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract post content, author, reposts, comments, likes, images",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        post_id = self._extract_post_id(url)
        if not post_id:
            return AdapterResult(ok=False, error="cannot extract post ID from URL")
        if action == "extract":
            return self._extract(post_id)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_post_id(self, url: str) -> str | None:
        match = re.search(r"/(\d+)/([A-Za-z0-9]+)", url)
        if match:
            return match.group(2)
        match = re.search(r"weibo\.com/detail/(\d+)", url)
        if match:
            return match.group(1)
        match = re.search(r"mid=(\d+)", url)
        return match.group(1) if match else None

    def _extract(self, post_id: str) -> AdapterResult:
        api_url = f"https://m.weibo.cn/statuses/show?id={post_id}"
        try:
            data = self._http_json(api_url, headers={"Referer": "https://m.weibo.cn/"})
            status = data.get("data", {})
            user = status.get("user", {})
            pics = status.get("pics", [])
            images = [p.get("large", {}).get("url", "") for p in pics if p.get("large")]
            text = re.sub(r"<[^>]+>", "", status.get("text", ""))
            return AdapterResult(
                ok=True,
                data={
                    "content": text,
                    "author": user.get("screen_name", ""),
                    "reposts": status.get("reposts_count", 0),
                    "comments": status.get("comments_count", 0),
                    "likes": status.get("attitudes_count", 0),
                    "images": images,
                    "post_id": post_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://m.weibo.cn/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
