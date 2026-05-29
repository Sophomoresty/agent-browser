"""V2EX adapter — topic extraction via public API."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class V2exAdapter(AdapterBase):
    domain = "v2ex.com"
    domain_patterns = ["*.v2ex.com", "v2ex.com"]
    auth_mode = AuthMode.PUBLIC
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract topic title, content preview, author, replies count",
                params={},
                requires_auth=False,
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")

        topic_id = self._extract_topic_id(url)
        if not topic_id:
            return AdapterResult(ok=False, error="cannot extract topic ID from URL")

        return self._extract(topic_id)

    def _extract_topic_id(self, url: str) -> str | None:
        match = re.search(r"/t/(\d+)", url)
        return match.group(1) if match else None

    def _extract(self, topic_id: str) -> AdapterResult:
        api_url = f"https://www.v2ex.com/api/v2/topics/{topic_id}"
        try:
            data = self._http_json(api_url)
            result = data.get("result", data)
            content = result.get("content", "") or ""
            preview = content[:200].strip()
            if len(content) > 200:
                preview += "..."
            return AdapterResult(
                ok=True,
                data={
                    "title": result.get("title", ""),
                    "content_preview": preview,
                    "author": result.get("member", {}).get("username", ""),
                    "replies": result.get("replies", 0),
                    "topic_id": topic_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.v2ex.com/api/v2/nodes/python")
            return resp.status_code == 200
        except Exception:
            return False
