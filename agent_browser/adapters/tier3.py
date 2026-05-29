"""Tier 3 adapters — require jsh for signature/crypto operations."""

from __future__ import annotations

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class DouyinApiAdapter(AdapterBase):
    domain = "douyin.com"
    domain_patterns = ["*.douyin.com"]
    auth_mode = AuthMode.INTERCEPT
    tier = 3
    requires_jsh = True
    min_jsh_version = "0.9.0"

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "signed_request": ActionDef(
                name="signed_request",
                description="Make signed API request with X-Bogus",
                params={"api_path": "API path", "params": "query params JSON"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        api_path = kwargs.get("api_path", "/aweme/v1/web/aweme/detail/")
        params = kwargs.get("params", {})
        jsh_result = self._jsh_call("crypto_hook_xbogus", {"url": url, "api_path": api_path, "params": params})
        if not jsh_result.get("ok"):
            return AdapterResult(ok=False, error=jsh_result.get("error", "jsh crypto-hook failed"))
        signed_url = jsh_result.get("data", {}).get("signed_url", "")
        if not signed_url:
            return AdapterResult(ok=False, error="no signed URL returned")
        try:
            resp = self._http_get(signed_url, headers={"Referer": "https://www.douyin.com/"})
            return AdapterResult(ok=True, data=resp.json())
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))


class BilibiliWbiAdapter(AdapterBase):
    domain = "bilibili.com"
    domain_patterns = ["*.bilibili.com"]
    auth_mode = AuthMode.INTERCEPT
    tier = 3
    requires_jsh = True
    min_jsh_version = "0.9.0"

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "signed_request": ActionDef(
                name="signed_request",
                description="Make WBI-signed API request",
                params={"api_url": "full API URL with params"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        api_url = kwargs.get("api_url", url)
        jsh_result = self._jsh_call("bilibili_wbi_sign", {"url": api_url})
        if not jsh_result.get("ok"):
            return AdapterResult(ok=False, error=jsh_result.get("error", "jsh WBI sign failed"))
        signed_url = jsh_result.get("data", {}).get("signed_url", "")
        try:
            resp = self._http_get(signed_url, headers={"Referer": "https://www.bilibili.com/"})
            return AdapterResult(ok=True, data=resp.json())
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))


class XiaohongshuXsAdapter(AdapterBase):
    domain = "xiaohongshu.com"
    domain_patterns = ["*.xiaohongshu.com"]
    auth_mode = AuthMode.INTERCEPT
    tier = 3
    requires_jsh = True
    min_jsh_version = "0.9.0"

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "signed_request": ActionDef(
                name="signed_request", description="Make X-s signed API request", params={"api_url": "API URL"}
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        api_url = kwargs.get("api_url", url)
        jsh_result = self._jsh_call("xiaohongshu_xs_sign", {"url": api_url})
        if not jsh_result.get("ok"):
            return AdapterResult(ok=False, error=jsh_result.get("error", "jsh X-s sign failed"))
        headers = jsh_result.get("data", {}).get("headers", {})
        try:
            resp = self._http_get(api_url, headers={**headers, "Referer": "https://www.xiaohongshu.com/"})
            return AdapterResult(ok=True, data=resp.json())
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))


class WeiboSignedAdapter(AdapterBase):
    domain = "weibo.com"
    domain_patterns = ["*.weibo.com", "*.weibo.cn"]
    auth_mode = AuthMode.INTERCEPT
    tier = 3
    requires_jsh = True
    min_jsh_version = "0.9.0"

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "signed_request": ActionDef(
                name="signed_request", description="Make signed Weibo API request", params={"api_url": "API URL"}
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        api_url = kwargs.get("api_url", url)
        jsh_result = self._jsh_call("weibo_sign", {"url": api_url})
        if not jsh_result.get("ok"):
            return AdapterResult(ok=False, error=jsh_result.get("error", "jsh weibo sign failed"))
        signed_url = jsh_result.get("data", {}).get("signed_url", api_url)
        headers = jsh_result.get("data", {}).get("headers", {})
        try:
            resp = self._http_get(signed_url, headers=headers)
            return AdapterResult(ok=True, data=resp.json())
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))


class ZhihuZseAdapter(AdapterBase):
    domain = "zhihu.com"
    domain_patterns = ["*.zhihu.com"]
    auth_mode = AuthMode.INTERCEPT
    tier = 3
    requires_jsh = True
    min_jsh_version = "0.9.0"

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "signed_request": ActionDef(
                name="signed_request", description="Make x-zse-96 signed request", params={"api_url": "API URL"}
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        api_url = kwargs.get("api_url", url)
        jsh_result = self._jsh_call("zhihu_zse96_sign", {"url": api_url})
        if not jsh_result.get("ok"):
            return AdapterResult(ok=False, error=jsh_result.get("error", "jsh zse96 sign failed"))
        headers = jsh_result.get("data", {}).get("headers", {})
        try:
            resp = self._http_get(api_url, headers={**headers, "Referer": "https://www.zhihu.com/"})
            return AdapterResult(ok=True, data=resp.json())
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))
