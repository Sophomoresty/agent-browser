"""Adapter registry — auto-discover, URL matching, tier routing."""

from __future__ import annotations

import fnmatch
import importlib
import re
from pathlib import Path
from typing import Any

from agent_browser.adapters.base import AdapterBase, AdapterResult, AuthMode
from agent_browser.exitcodes import EX_NOPERM, EX_UNAVAILABLE


class AdapterRegistry:
    """Registry of all available adapters with URL-based matching."""

    def __init__(self):
        self._adapters: dict[str, type[AdapterBase]] = {}
        self._loaded = False

    def register(self, adapter_cls: type[AdapterBase]):
        name = adapter_cls.__name__.lower().replace("adapter", "")
        self._adapters[name] = adapter_cls

    def discover(self):
        if self._loaded:
            return
        adapters_dir = Path(__file__).parent
        for f in adapters_dir.glob("*.py"):
            if f.name.startswith("_") or f.name in ("base.py", "registry.py"):
                continue
            module_name = f"agent_browser.adapters.{f.stem}"
            try:
                mod = importlib.import_module(module_name)
                for attr_name in dir(mod):
                    attr = getattr(mod, attr_name)
                    if (
                        isinstance(attr, type)
                        and issubclass(attr, AdapterBase)
                        and attr is not AdapterBase
                        and (attr.domain or getattr(attr, "domain_patterns", None))
                    ):
                        self.register(attr)
            except Exception:
                pass
        self._loaded = True

    def match_url(self, url: str) -> type[AdapterBase] | None:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        host = parsed.netloc.lower()

        best_match = None
        best_specificity = -1

        for adapter_cls in self._adapters.values():
            specificity = 0
            matched = False
            for pattern in adapter_cls.domain_patterns:
                if pattern == "*":
                    matched = True
                    specificity = 0
                elif fnmatch.fnmatch(host, pattern) or fnmatch.fnmatch(host, f"*.{pattern}"):
                    matched = True
                    specificity = len(pattern)
            if not matched and adapter_cls.domain and adapter_cls.domain in host:
                matched = True
                specificity = len(adapter_cls.domain) + 10

            if matched and specificity > best_specificity:
                best_match = adapter_cls
                best_specificity = specificity

        return best_match

    def get(self, name: str) -> type[AdapterBase] | None:
        return self._adapters.get(name.lower())

    def list_all(self) -> list[dict[str, Any]]:
        self.discover()
        result = []
        for name, cls in sorted(self._adapters.items()):
            instance = cls()
            result.append(
                {
                    "name": name,
                    "domain": cls.domain,
                    "auth_mode": cls.auth_mode.value,
                    "tier": cls.tier,
                    "requires_jsh": cls.requires_jsh,
                    "actions": list(instance.actions.keys()),
                }
            )
        return result

    def run(
        self,
        url: str,
        action: str,
        *,
        cookies: dict[str, str] | None = None,
        vault: dict[str, str] | None = None,
        **kwargs,
    ) -> AdapterResult:
        self.discover()
        adapter_cls = self.match_url(url)
        if not adapter_cls:
            return AdapterResult(ok=False, error=f"no adapter found for URL: {url}", exit_code=EX_UNAVAILABLE)

        instance = adapter_cls()

        if instance.requires_jsh and instance.min_jsh_version:
            if not _check_jsh_version(instance.min_jsh_version):
                return AdapterResult(
                    ok=False, error=f"requires jsh >= {instance.min_jsh_version}", exit_code=EX_UNAVAILABLE
                )

        if instance.auth_mode in (AuthMode.COOKIE, AuthMode.TOKEN, AuthMode.INTERCEPT):
            if not cookies:
                from agent_browser.media_common import get_cookies_for_domain

                cookies = get_cookies_for_domain(adapter_cls.domain)
            if not cookies and instance.auth_mode != AuthMode.PUBLIC:
                return AdapterResult(
                    ok=False,
                    error=f"authentication required. Run: ab cookie-sync --domain {adapter_cls.domain} --execute",
                    exit_code=EX_NOPERM,
                )

        instance.setup(cookies=cookies, vault=vault)

        if action not in instance.actions:
            available = ", ".join(instance.actions.keys())
            return AdapterResult(ok=False, error=f"unknown action '{action}'. Available: {available}")

        try:
            return instance.execute(action, url, **kwargs)
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def test_adapter(self, name: str) -> dict[str, Any]:
        self.discover()
        adapter_cls = self.get(name)
        if not adapter_cls:
            return {"ok": False, "error": f"adapter '{name}' not found"}
        instance = adapter_cls()
        try:
            healthy = instance.health_check()
            return {"ok": healthy, "adapter": name, "tier": instance.tier}
        except Exception as exc:
            return {"ok": False, "adapter": name, "error": str(exc)}


def _check_jsh_version(min_version: str) -> bool:
    import subprocess

    try:
        result = subprocess.run(["jsh", "--version"], capture_output=True, text=True, timeout=5)
        if result.returncode != 0:
            return False
        current = result.stdout.strip()
        return _version_gte(current, min_version)
    except Exception:
        return False


def _version_gte(current: str, minimum: str) -> bool:
    def parse(v):
        return [int(x) for x in re.findall(r"\d+", v)]

    return parse(current) >= parse(minimum)


_registry: AdapterRegistry | None = None


def get_registry() -> AdapterRegistry:
    global _registry
    if _registry is None:
        _registry = AdapterRegistry()
        _registry.discover()
    return _registry
