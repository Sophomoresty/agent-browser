"""Reddit adapter — extract post metadata."""

from __future__ import annotations

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class RedditAdapter(AdapterBase):
    domain = "reddit.com"
    domain_patterns = ["reddit.com", "*.reddit.com", "old.reddit.com"]
    auth_mode = AuthMode.COOKIE
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract post title, score, comments count, author, subreddit",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")
        json_url = self._to_json_url(url)
        if not json_url:
            return AdapterResult(ok=False, error="cannot build JSON API URL from input")
        try:
            data = self._http_json(json_url, headers={"Accept": "application/json"})
            post = data[0]["data"]["children"][0]["data"]
            return AdapterResult(
                ok=True,
                data={
                    "title": post.get("title", ""),
                    "score": post.get("score", 0),
                    "comments": post.get("num_comments", 0),
                    "author": post.get("author", ""),
                    "subreddit": post.get("subreddit", ""),
                    "url": post.get("url", ""),
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _to_json_url(self, url: str) -> str | None:
        url = url.rstrip("/")
        if "/comments/" not in url:
            return None
        if url.endswith(".json"):
            return url
        return url + ".json"

    def health_check(self) -> bool:
        try:
            self._http_get("https://www.reddit.com/r/all.json?limit=1")
            return True
        except Exception:
            return False
