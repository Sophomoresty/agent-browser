"""Security: domain allowlist, action policy, auth vault, content boundaries."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

CONFIG_DIR = Path(os.environ.get("AGENT_BROWSER_CONFIG_DIR", str(Path.home() / ".config/agent-browser-cli")))
POLICY_FILE = CONFIG_DIR / "policy.json"


class DomainAllowlist:
    def __init__(self, domains: list[str] | None = None):
        self._domains: set[str] = set()
        if domains:
            self._domains = {d.lower().strip() for d in domains if d.strip()}
        if not self._domains:
            env = os.environ.get("AGENT_BROWSER_ALLOW_DOMAINS", "")
            if env:
                self._domains = {d.lower().strip() for d in env.split(",") if d.strip()}
        if not self._domains:
            self._domains = self._load_from_file()

    def _load_from_file(self) -> set[str]:
        if not POLICY_FILE.exists():
            return set()
        try:
            data = json.loads(POLICY_FILE.read_text(encoding="utf-8"))
            return {d.lower().strip() for d in data.get("allow_domains", []) if d.strip()}
        except Exception:
            return set()

    @property
    def active(self) -> bool:
        return bool(self._domains)

    def check(self, url: str) -> dict[str, Any]:
        if not self._domains:
            return {"allowed": True}
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not host:
            return {"allowed": False, "reason": "no_host", "url": url}
        if host in self._domains:
            return {"allowed": True}
        for domain in self._domains:
            if host.endswith("." + domain):
                return {"allowed": True}
        return {
            "allowed": False,
            "reason": "domain_not_in_allowlist",
            "host": host,
            "allowed_domains": sorted(self._domains),
            "url": url,
        }


def check_domain(url: str, allow_domains: list[str] | None = None) -> dict[str, Any]:
    return DomainAllowlist(allow_domains).check(url)


def wrap_content_boundaries(output: str) -> str:
    return f"<agent-browser-output>\n{output}\n</agent-browser-output>"
