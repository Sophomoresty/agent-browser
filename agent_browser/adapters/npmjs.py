"""npm registry adapter — package metadata extraction."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class NpmjsAdapter(AdapterBase):
    domain = "npmjs.com"
    domain_patterns = ["*.npmjs.com", "npmjs.com"]
    auth_mode = AuthMode.PUBLIC
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract package name, version, description, weekly downloads",
                params={},
                requires_auth=False,
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")

        package_name = self._extract_package_name(url)
        if not package_name:
            return AdapterResult(ok=False, error="cannot extract package name from URL")

        return self._extract(package_name)

    def _extract_package_name(self, url: str) -> str | None:
        parsed = urlparse(url)
        path = parsed.path.strip("/")
        # Handle /package/@scope/name or /package/name
        match = re.match(r"package/((?:@[^/]+/)?[^/]+)", path)
        if match:
            return match.group(1)
        # Bare path like /@scope/name or /name
        match = re.match(r"((?:@[^/]+/)?[^/]+)$", path)
        return match.group(1) if match else None

    def _extract(self, package_name: str) -> AdapterResult:
        registry_url = f"https://registry.npmjs.org/{package_name}"
        downloads_url = f"https://api.npmjs.org/downloads/point/last-week/{package_name}"

        try:
            meta = self._http_json(registry_url)
        except Exception as exc:
            return AdapterResult(ok=False, error=f"registry request failed: {exc}")

        dist_tags = meta.get("dist-tags", {})
        latest_version = dist_tags.get("latest", "")
        description = meta.get("description", "")

        # Get weekly downloads
        weekly_downloads = 0
        try:
            dl_data = self._http_json(downloads_url)
            weekly_downloads = dl_data.get("downloads", 0)
        except Exception:
            pass

        return AdapterResult(
            ok=True,
            data={
                "name": package_name,
                "version": latest_version,
                "description": description,
                "weekly_downloads": weekly_downloads,
            },
        )

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://registry.npmjs.org/lodash")
            return resp.status_code == 200
        except Exception:
            return False
