"""Twitter/X adapter — tweet extraction via cookie-based access."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class TwitterAdapter(AdapterBase):
    domain = "twitter.com"
    domain_patterns = ["twitter.com", "*.twitter.com", "x.com", "*.x.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract tweet text, author, likes, retweets, replies",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        tweet_id = self._extract_tweet_id(url)
        if not tweet_id:
            return AdapterResult(ok=False, error="cannot extract tweet ID from URL")
        if action == "extract":
            return self._extract(tweet_id)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_tweet_id(self, url: str) -> str | None:
        match = re.search(r"/status/(\d+)", url)
        return match.group(1) if match else None

    def _extract(self, tweet_id: str) -> AdapterResult:
        syndication_url = f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token=0"
        try:
            data = self._http_json(
                syndication_url,
                headers={
                    "Referer": "https://platform.twitter.com/",
                },
            )
            user = data.get("user", {})
            return AdapterResult(
                ok=True,
                data={
                    "text": data.get("text", ""),
                    "author": user.get("name", ""),
                    "author_handle": user.get("screen_name", ""),
                    "likes": data.get("favorite_count", 0),
                    "retweets": data.get("conversation_count", 0),
                    "replies": data.get("reply_count", 0),
                    "tweet_id": tweet_id,
                    "created_at": data.get("created_at", ""),
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            resp = self._http_get(
                "https://cdn.syndication.twimg.com/tweet-result?id=20&token=0",
                headers={"Referer": "https://platform.twitter.com/"},
            )
            return resp.status_code == 200
        except Exception:
            return False
