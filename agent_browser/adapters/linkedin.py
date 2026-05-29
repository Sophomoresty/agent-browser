"""LinkedIn adapter — profile extraction (requires cookie)."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class LinkedinAdapter(AdapterBase):
    domain = "linkedin.com"
    domain_patterns = ["*.linkedin.com", "www.linkedin.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract profile name, headline, connections",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        username = self._extract_username(url)
        if not username:
            return AdapterResult(ok=False, error="cannot extract username from URL")
        if action == "extract":
            return self._extract(username, url)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_username(self, url: str) -> str | None:
        match = re.search(r"/in/([^/?#]+)", url)
        return match.group(1) if match else None

    def _extract(self, username: str, url: str) -> AdapterResult:
        api_url = f"https://www.linkedin.com/voyager/api/identity/profiles/{username}/profileView"
        try:
            data = self._http_json(
                api_url,
                headers={
                    "Referer": "https://www.linkedin.com/",
                    "csrf-token": self.cookies.get("JSESSIONID", "").strip('"'),
                },
            )
            profile = data.get("profile", {})
            return AdapterResult(
                ok=True,
                data={
                    "name": f"{profile.get('firstName', '')} {profile.get('lastName', '')}".strip(),
                    "headline": profile.get("headline", ""),
                    "connections": profile.get("connectionCount", 0),
                    "location": profile.get("locationName", ""),
                    "username": username,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.linkedin.com/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
