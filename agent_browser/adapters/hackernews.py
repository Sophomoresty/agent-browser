"""Hacker News adapter — extract story metadata via Firebase API."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class HackernewsAdapter(AdapterBase):
    domain = "news.ycombinator.com"
    domain_patterns = ["news.ycombinator.com"]
    auth_mode = AuthMode.PUBLIC
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract story title, score, author, comments count",
                params={},
                requires_auth=False,
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")
        item_id = self._parse_id(url)
        if not item_id:
            return AdapterResult(ok=False, error="cannot extract item ID from URL")
        try:
            api_url = f"https://hacker-news.firebaseio.com/v0/item/{item_id}.json"
            data = self._http_json(api_url)
            if not data:
                return AdapterResult(ok=False, error="item not found")
            return AdapterResult(
                ok=True,
                data={
                    "id": data.get("id"),
                    "title": data.get("title", ""),
                    "score": data.get("score", 0),
                    "author": data.get("by", ""),
                    "comments": len(data.get("kids", [])),
                    "url": data.get("url", ""),
                    "type": data.get("type", ""),
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _parse_id(self, url: str) -> str | None:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        if "id" in qs:
            return qs["id"][0]
        match = re.search(r"item\?id=(\d+)", url)
        return match.group(1) if match else None

    def health_check(self) -> bool:
        try:
            data = self._http_json("https://hacker-news.firebaseio.com/v0/topstories.json")
            return isinstance(data, list) and len(data) > 0
        except Exception:
            return False
