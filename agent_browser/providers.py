"""Cloud browser provider integration: browserless, browserbase."""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any


class BrowserProvider:
    def __init__(self, provider: str, url: str = "", api_key: str = ""):
        self.provider = provider.lower()
        self.url = url or os.environ.get(f"AGENT_BROWSER_{provider.upper()}_URL", "")
        self.api_key = api_key or os.environ.get(f"AGENT_BROWSER_{provider.upper()}_API_KEY", "")

    def connect(self) -> dict[str, Any]:
        if self.provider == "browserless":
            return self._connect_browserless()
        if self.provider == "browserbase":
            return self._connect_browserbase()
        return {"ok": False, "error": f"unsupported provider: {self.provider}"}

    def _connect_browserless(self) -> dict[str, Any]:
        base = self.url or "ws://localhost:3000"
        ws_url = f"{base}?token={self.api_key}" if self.api_key else base
        return {"ok": True, "provider": "browserless", "ws_url": ws_url, "type": "websocket"}

    def _connect_browserbase(self) -> dict[str, Any]:
        if not self.api_key:
            return {"ok": False, "error": "AGENT_BROWSER_BROWSERBASE_API_KEY required"}
        base = self.url or "https://www.browserbase.com/v1"
        try:
            req = urllib.request.Request(
                f"{base}/sessions",
                data=json.dumps({"projectId": os.environ.get("AGENT_BROWSER_BROWSERBASE_PROJECT", "")}).encode(),
                headers={"x-bb-api-key": self.api_key, "content-type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
                return {
                    "ok": True,
                    "provider": "browserbase",
                    "session_id": data.get("id"),
                    "ws_url": data.get("connectUrl"),
                    "type": "websocket",
                }
        except Exception as exc:
            return {"ok": False, "error": f"browserbase connect failed: {exc}"}


def resolve_provider(provider: str, url: str = "", api_key: str = "") -> dict[str, Any]:
    if not provider:
        return {"ok": True, "provider": "local", "type": "local"}
    return BrowserProvider(provider, url, api_key).connect()
