"""Wikipedia adapter — extract article title and summary via API."""
from __future__ import annotations

from urllib.parse import unquote, urlparse

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class WikipediaAdapter(AdapterBase):
    domain = "wikipedia.org"
    domain_patterns = ["*.wikipedia.org", "wikipedia.org"]
    auth_mode = AuthMode.PUBLIC
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract article title and summary",
                params={},
                requires_auth=False,
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")
        lang, title = self._parse_article(url)
        if not title:
            return AdapterResult(ok=False, error="cannot extract article title from URL")
        try:
            api_url = (
                f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
                f"{title}"
            )
            data = self._http_json(api_url)
            return AdapterResult(ok=True, data={
                "title": data.get("title", ""),
                "summary": data.get("extract", ""),
                "description": data.get("description", ""),
                "lang": lang,
                "page_url": data.get("content_urls", {}).get("desktop", {}).get("page", ""),
            })
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _parse_article(self, url: str) -> tuple[str, str | None]:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        lang = "en"
        if "." in host:
            parts = host.split(".")
            if parts[0] != "www" and parts[0] != "wikipedia":
                lang = parts[0]
        path = parsed.path
        if "/wiki/" in path:
            title = path.split("/wiki/", 1)[1]
            return lang, unquote(title)
        return lang, None

    def health_check(self) -> bool:
        try:
            data = self._http_json(
                "https://en.wikipedia.org/api/rest_v1/page/summary/Main_Page"
            )
            return "title" in data
        except Exception:
            return False
