"""Proxy management — per-session proxy configuration."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_PROXY_FILE = Path(os.environ.get("AB_PROXY_FILE", os.path.expanduser("~/.local/share/agent-browser-cli/proxies.txt")))
_STATE_FILE = Path(
    os.environ.get("AB_PROXY_STATE", os.path.expanduser("~/.local/share/agent-browser-cli/proxy_state.json"))
)
DEFAULT_PROXY = os.environ.get(
    "AB_DEFAULT_PROXY", os.environ.get("PROXY_LLM_HTTP", "http://127.0.0.1:7890")
).strip()
_FORBIDDEN_PROXY_MARKERS = ("18701",)


def _is_forbidden_proxy(proxy_url: str | None) -> bool:
    text = (proxy_url or "").strip().lower()
    return any(marker in text for marker in _FORBIDDEN_PROXY_MARKERS)


def set_proxy(proxy_url: str) -> dict[str, Any]:
    if _is_forbidden_proxy(proxy_url):
        return {
            "ok": False,
            "error": "forbidden_proxy",
            "proxy": DEFAULT_PROXY,
            "rejected": proxy_url,
            "note": "18701 is not the AB default. Use http://127.0.0.1:7890.",
        }
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state = _load_state()
    state["current"] = proxy_url
    _save_state(state)
    return {"ok": True, "proxy": proxy_url, "note": "Proxy will apply to new sessions. Existing sessions need restart."}


def current_proxy() -> str:
    """Effective proxy for an observation, without repairing or creating state."""
    current = _load_state().get("current")
    return current if current and not _is_forbidden_proxy(current) else DEFAULT_PROXY


def get_proxy() -> str | None:
    state = _load_state()
    current = state.get("current")
    if not current or _is_forbidden_proxy(current):
        if current != DEFAULT_PROXY:
            state["current"] = DEFAULT_PROXY
            _save_state(state)
        return DEFAULT_PROXY
    return current


def clear_proxy() -> dict[str, Any]:
    state = _load_state()
    state["current"] = DEFAULT_PROXY
    _save_state(state)
    return {"ok": True, "proxy": DEFAULT_PROXY}


def rotate_proxy() -> dict[str, Any]:
    proxies = load_proxy_list()
    if not proxies:
        return {"ok": False, "error": f"no proxies in {_PROXY_FILE}", "proxy": DEFAULT_PROXY}
    state = _load_state()
    idx = state.get("rotate_index", -1) + 1
    if idx >= len(proxies):
        idx = 0
    state["rotate_index"] = idx
    state["current"] = proxies[idx]
    _save_state(state)
    return {"ok": True, "proxy": proxies[idx], "index": idx, "total": len(proxies)}


def load_proxy_list() -> list[str]:
    if not _PROXY_FILE.exists():
        return []
    lines = _PROXY_FILE.read_text().strip().splitlines()
    return [
        line.strip()
        for line in lines
        if line.strip() and not line.startswith("#") and not _is_forbidden_proxy(line)
    ]


def _load_state() -> dict:
    if _STATE_FILE.exists():
        try:
            return json.loads(_STATE_FILE.read_text())
        except Exception:
            pass
    return {}


def _save_state(state: dict):
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    _STATE_FILE.write_text(json.dumps(state, indent=2))
