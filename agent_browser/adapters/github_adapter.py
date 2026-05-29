"""GitHub adapter — extract repository metadata."""

from __future__ import annotations

from urllib.parse import urlparse

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class GithubAdapter(AdapterBase):
    domain = "github.com"
    domain_patterns = ["github.com", "*.github.com"]
    auth_mode = AuthMode.COOKIE
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract repo description, stars, forks, language, topics",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")
        owner, repo = self._parse_repo(url)
        if not owner or not repo:
            return AdapterResult(ok=False, error="cannot parse owner/repo from URL")
        try:
            data = self._http_json(f"https://api.github.com/repos/{owner}/{repo}")
            return AdapterResult(
                ok=True,
                data={
                    "owner": owner,
                    "repo": repo,
                    "description": data.get("description", ""),
                    "stars": data.get("stargazers_count", 0),
                    "forks": data.get("forks_count", 0),
                    "language": data.get("language", ""),
                    "topics": data.get("topics", []),
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _parse_repo(self, url: str) -> tuple[str | None, str | None]:
        path = urlparse(url).path.strip("/")
        parts = path.split("/")
        if len(parts) >= 2:
            return parts[0], parts[1]
        return None, None

    def health_check(self) -> bool:
        try:
            self._http_get("https://api.github.com/rate_limit")
            return True
        except Exception:
            return False
