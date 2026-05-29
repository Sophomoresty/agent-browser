"""Adapter base classes — defines the contract for site-specific adapters."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class AuthMode(Enum):
    PUBLIC = "public"
    COOKIE = "cookie"
    TOKEN = "token"
    INTERCEPT = "intercept"


@dataclass
class ActionDef:
    name: str
    description: str = ""
    params: dict[str, str] = field(default_factory=dict)
    requires_auth: bool = True


@dataclass
class AdapterResult:
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    artifacts: list[str] = field(default_factory=list)
    error: str | None = None
    exit_code: int = 0

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"ok": self.ok}
        if self.data:
            d["data"] = self.data
        if self.artifacts:
            d["artifacts"] = self.artifacts
        if self.error:
            d["error"] = self.error
        if self.exit_code:
            d["exit_code"] = self.exit_code
        return d


class AdapterBase(ABC):
    """Base class for all site adapters."""

    domain: str = ""
    domain_patterns: list[str] = []
    auth_mode: AuthMode = AuthMode.PUBLIC
    tier: int = 1
    requires_jsh: bool = False
    min_jsh_version: str | None = None
    vault_keys: list[str] = []

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if not cls.domain_patterns and cls.domain:
            cls.domain_patterns = [f"*.{cls.domain}", cls.domain]

    @property
    @abstractmethod
    def actions(self) -> dict[str, ActionDef]:
        ...

    @abstractmethod
    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        ...

    def health_check(self) -> bool:
        return True

    def setup(self, cookies: dict[str, str] | None = None, vault: dict[str, str] | None = None):
        self._cookies = cookies or {}
        self._vault = vault or {}

    @property
    def cookies(self) -> dict[str, str]:
        return getattr(self, "_cookies", {})

    @property
    def vault(self) -> dict[str, str]:
        return getattr(self, "_vault", {})

    def _http_get(self, url: str, *, headers: dict | None = None, timeout: float = 15.0) -> Any:
        import httpx
        h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0"}
        if self._cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        if headers:
            h.update(headers)
        with httpx.Client(timeout=timeout, follow_redirects=True, http2=True) as client:
            resp = client.get(url, headers=h)
            resp.raise_for_status()
            return resp

    def _http_json(self, url: str, **kwargs) -> dict:
        resp = self._http_get(url, **kwargs)
        return resp.json()

    def _jsh_call(self, tool_name: str, params: dict | None = None) -> dict[str, Any]:
        if not self.requires_jsh:
            return {"ok": False, "error": "adapter does not require jsh"}
        import json
        import os
        import subprocess
        env = os.environ.copy()
        if params:
            env["JSH_PARAMS"] = json.dumps(params)
        if self._cookies:
            env["JSH_COOKIES"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        try:
            result = subprocess.run(
                ["jsh", "tool", tool_name, "--compact"],
                capture_output=True, text=True, timeout=30, env=env
            )
            if result.returncode != 0:
                return {"ok": False, "error": result.stderr.strip() or "jsh call failed"}
            return json.loads(result.stdout)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def info(self) -> dict[str, Any]:
        return {
            "name": self.__class__.__name__,
            "domain": self.domain,
            "auth_mode": self.auth_mode.value,
            "tier": self.tier,
            "requires_jsh": self.requires_jsh,
            "actions": {k: {"description": v.description, "params": v.params} for k, v in self.actions.items()},
        }
