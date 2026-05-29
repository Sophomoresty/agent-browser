"""Adapter auto-generation — rule-based analysis of page structure to produce adapter skeleton."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from agent_browser.adapters.base import AuthMode


def generate_adapter(
    url: str, *, page_html: str | None = None, network_requests: list[dict] | None = None
) -> dict[str, Any]:
    """Analyze a URL and generate an adapter skeleton.

    Uses rule-based heuristics (no LLM):
    1. Detect auth mode from page/network
    2. Detect content type (article, gallery, video, table)
    3. Generate Python adapter code
    """
    parsed = urlparse(url)
    domain = parsed.netloc.replace("www.", "")
    class_name = _domain_to_class_name(domain)

    auth_mode = _detect_auth_mode(page_html, network_requests)
    content_type = _detect_content_type(page_html, network_requests)
    tier = 1 if auth_mode == AuthMode.PUBLIC else 2
    api_endpoints = _detect_api_endpoints(network_requests) if network_requests else []

    code = _render_template(
        class_name=class_name,
        domain=domain,
        auth_mode=auth_mode,
        tier=tier,
        content_type=content_type,
        api_endpoints=api_endpoints,
    )

    return {
        "ok": True,
        "domain": domain,
        "class_name": class_name,
        "auth_mode": auth_mode.value,
        "tier": tier,
        "content_type": content_type,
        "api_endpoints": api_endpoints,
        "code": code,
        "code_lines": len(code.splitlines()),
    }


def _domain_to_class_name(domain: str) -> str:
    parts = domain.split(".")
    name = parts[0] if parts else "unknown"
    return name.capitalize() + "Adapter"


def _detect_auth_mode(html: str | None, requests: list[dict] | None) -> AuthMode:
    if html:
        if re.search(r"<form[^>]*login|<input[^>]*password|sign.?in", html, re.I):
            return AuthMode.COOKIE
        if re.search(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", html):
            return AuthMode.TOKEN

    if requests:
        for req in requests:
            headers = req.get("headers", {})
            if "authorization" in str(headers).lower():
                return AuthMode.TOKEN
            if "cookie" in str(headers).lower():
                return AuthMode.COOKIE

    return AuthMode.PUBLIC


def _detect_content_type(html: str | None, requests: list[dict] | None) -> str:
    if not html:
        return "unknown"

    if re.search(r'<video|<source[^>]+type=["\']video|\.m3u8|\.mp4', html, re.I):
        return "video"
    if len(re.findall(r"<img[^>]+src=", html)) > 10:
        return "gallery"
    if re.search(r"<table[^>]*>.*?<tr.*?<td", html, re.DOTALL | re.I):
        return "table"
    if re.search(r"<article|<p[^>]*>.*?</p>.*?<p", html, re.DOTALL | re.I):
        return "article"

    return "generic"


def _detect_api_endpoints(requests: list[dict]) -> list[str]:
    endpoints = []
    for req in requests:
        url = req.get("url", "")
        if "/api/" in url or "/v1/" in url or "/v2/" in url:
            parsed = urlparse(url)
            endpoints.append(parsed.path)
    return list(set(endpoints))[:5]


def _render_template(
    *, class_name: str, domain: str, auth_mode: AuthMode, tier: int, content_type: str, api_endpoints: list[str]
) -> str:
    actions_code = _actions_for_content_type(content_type)
    execute_code = _execute_for_content_type(content_type)
    api_comment = ""
    if api_endpoints:
        api_comment = f"\n    # Detected API endpoints: {', '.join(api_endpoints)}"

    return f'''"""Auto-generated adapter for {domain} — review and customize before use."""
from __future__ import annotations

import re
from agent_browser.adapters.base import AdapterBase, AdapterResult, ActionDef, AuthMode


class {class_name}(AdapterBase):
    domain = "{domain}"
    domain_patterns = ["*.{domain}", "{domain}"]
    auth_mode = AuthMode.{auth_mode.name}
    tier = {tier}{api_comment}

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {{
{actions_code}
        }}

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
{execute_code}

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://{domain}/")
            return resp.status_code == 200
        except Exception:
            return False
'''


def _actions_for_content_type(content_type: str) -> str:
    if content_type == "video":
        return '            "extract": ActionDef(name="extract", description="Extract video metadata"),\n            "download": ActionDef(name="download", description="Download video", params={"quality": "best|1080p|720p"}),'
    if content_type == "gallery":
        return '            "extract": ActionDef(name="extract", description="Extract image URLs"),\n            "download": ActionDef(name="download", description="Download all images", params={"output_dir": "output directory"}),'
    if content_type == "table":
        return '            "extract": ActionDef(name="extract", description="Extract table data as JSON"),'
    return '            "extract": ActionDef(name="extract", description="Extract page content"),'


def _execute_for_content_type(content_type: str) -> str:
    return """        if action == "extract":
            try:
                resp = self._http_get(url)
                # TODO: Parse response and extract structured data
                return AdapterResult(ok=True, data={"url": url, "status": resp.status_code})
            except Exception as exc:
                return AdapterResult(ok=False, error=str(exc))
        return AdapterResult(ok=False, error=f"action '{action}' not implemented")"""
