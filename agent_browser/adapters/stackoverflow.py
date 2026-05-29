"""Stack Overflow adapter — extract question metadata."""
from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class StackoverflowAdapter(AdapterBase):
    domain = "stackoverflow.com"
    domain_patterns = ["stackoverflow.com", "*.stackoverflow.com"]
    auth_mode = AuthMode.COOKIE
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract question title, score, answers count, tags",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action != "extract":
            return AdapterResult(ok=False, error=f"unknown action: {action}")
        qid = self._parse_question_id(url)
        if not qid:
            return AdapterResult(ok=False, error="cannot extract question ID from URL")
        try:
            api_url = (
                f"https://api.stackexchange.com/2.3/questions/{qid}"
                f"?order=desc&sort=activity&site=stackoverflow"
            )
            data = self._http_json(api_url)
            items = data.get("items", [])
            if not items:
                return AdapterResult(ok=False, error="question not found")
            q = items[0]
            return AdapterResult(ok=True, data={
                "question_id": q.get("question_id"),
                "title": q.get("title", ""),
                "score": q.get("score", 0),
                "answers": q.get("answer_count", 0),
                "tags": q.get("tags", []),
                "is_answered": q.get("is_answered", False),
                "link": q.get("link", ""),
            })
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _parse_question_id(self, url: str) -> str | None:
        match = re.search(r'/questions/(\d+)', url)
        return match.group(1) if match else None

    def health_check(self) -> bool:
        try:
            data = self._http_json(
                "https://api.stackexchange.com/2.3/info?site=stackoverflow"
            )
            return "items" in data
        except Exception:
            return False
