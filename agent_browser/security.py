"""Security: domain allowlist, action policy, auth vault, content boundaries."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

CONFIG_DIR = Path(os.environ.get("AGENT_BROWSER_CONFIG_DIR", str(Path.home() / ".config/agent-browser-cli")))
POLICY_FILE = CONFIG_DIR / "policy.json"
ACTION_POLICY_FILE = CONFIG_DIR / "action-policy.json"
VAULT_FILE = CONFIG_DIR / "vault.enc"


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


class ActionPolicy:
    def __init__(self):
        self._deny: list[str] = []
        self._confirm: list[str] = []
        self._load()

    def _load(self) -> None:
        if not ACTION_POLICY_FILE.exists():
            return
        try:
            data = json.loads(ACTION_POLICY_FILE.read_text(encoding="utf-8"))
            self._deny = data.get("deny", [])
            self._confirm = data.get("confirm", [])
        except Exception:
            pass

    @property
    def active(self) -> bool:
        return bool(self._deny or self._confirm)

    def check(self, action: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.active:
            return {"allowed": True}
        for pattern in self._deny:
            if self._matches(pattern, action, context):
                return {"allowed": False, "reason": "action_denied_by_policy", "action": action, "pattern": pattern}
        for pattern in self._confirm:
            if self._matches(pattern, action, context):
                return {
                    "allowed": False,
                    "reason": "action_needs_confirmation",
                    "action": action,
                    "pattern": pattern,
                    "confirm_required": True,
                }
        return {"allowed": True}

    @staticmethod
    def _matches(pattern: str, action: str, context: dict[str, Any] | None) -> bool:
        if "[" in pattern:
            base = pattern.split("[")[0]
            return action.startswith(base)
        return action == pattern or action.startswith(pattern + ".")


def check_action(action: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
    return ActionPolicy().check(action, context)


class AuthVault:
    def __init__(self):
        self._entries: dict[str, dict[str, str]] = {}
        self._load()

    def _derive_key(self) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

        machine_id = self._machine_id()
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=machine_id.encode(), iterations=100000)
        return kdf.derive(b"agent-browser-vault-key")

    @staticmethod
    def _machine_id() -> str:
        for path in ["/etc/machine-id", "/var/lib/dbus/machine-id"]:
            try:
                return Path(path).read_text().strip()
            except Exception:
                continue
        return os.environ.get("COMPUTERNAME", os.environ.get("HOSTNAME", "default"))

    def _load(self) -> None:
        if not VAULT_FILE.exists():
            return
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            raw = VAULT_FILE.read_bytes()
            nonce, ciphertext = raw[:12], raw[12:]
            key = self._derive_key()
            aesgcm = AESGCM(key)
            plaintext = aesgcm.decrypt(nonce, ciphertext, None)
            self._entries = json.loads(plaintext.decode("utf-8"))
        except Exception:
            self._entries = {}

    def _save(self) -> None:
        import secrets

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        key = self._derive_key()
        aesgcm = AESGCM(key)
        nonce = secrets.token_bytes(12)
        plaintext = json.dumps(self._entries).encode("utf-8")
        ciphertext = aesgcm.encrypt(nonce, plaintext, None)
        VAULT_FILE.write_bytes(nonce + ciphertext)

    def add(self, name: str, username: str, password: str) -> dict[str, Any]:
        self._entries[name] = {"username": username, "password": password}
        self._save()
        return {"ok": True, "name": name, "stored": True}

    def remove(self, name: str) -> dict[str, Any]:
        if name in self._entries:
            del self._entries[name]
            self._save()
            return {"ok": True, "name": name, "removed": True}
        return {"ok": False, "error": "not_found", "name": name}

    def list_names(self) -> list[str]:
        return sorted(self._entries.keys())

    def get(self, name: str) -> dict[str, str] | None:
        return self._entries.get(name)

    @property
    def count(self) -> int:
        return len(self._entries)
