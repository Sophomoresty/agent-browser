"""Agent-friendly output formatting: minimal, high-density, low-token."""

from __future__ import annotations

import os
from typing import Any

AGENT_MODE = bool(os.environ.get("AGENT_BROWSER_AGENT_MODE") or os.environ.get("AB_AGENT"))


def is_agent_mode(args: object = None) -> bool:
    """Free-text agent output is opt-in via --agent or AB_AGENT=1.

    The default JSON envelope is already agent-friendly (structured, parseable,
    carries recovery hints). The free-text path here is a denser legacy format
    some skills still pin to. Until the two output systems are unified we keep
    this opt-in so agents/tests get predictable JSON by default."""
    if args is not None and getattr(args, "human", False):
        return False
    if args is not None and getattr(args, "agent", False):
        return True
    return AGENT_MODE


def format_refs(refs: list[dict[str, Any]], *, url: str = "", title: str = "") -> str:
    lines = []
    if url:
        lines.append(f"[{title or url}]")
        lines.append(url)
        lines.append("")
    for ref in refs:
        tag = ref.get("tag", "?")
        text = (ref.get("text") or "").strip()[:80]
        r = ref.get("ref", "?")
        href = ref.get("href") or ""
        suffix = f" → {href}" if href and tag == "a" else ""
        lines.append(f'{r} [{tag}] "{text}"{suffix}')
    if not refs:
        lines.append("(no interactive elements found)")
    return "\n".join(lines)


def format_action_result(result: dict[str, Any], *, ref: str = "", action: str = "") -> str:
    ok = result.get("ok", False)
    if ok:
        tag = result.get("tag", "")
        # `get` reads element content — surface it, otherwise the read value is lost.
        if action == "get":
            text = result.get("text", "")
            href = result.get("href")
            suffix = f" → {href}" if href else ""
            return f'OK: get {ref} [{tag}] "{text}"{suffix}'
        if action == "select":
            return f'OK: select {ref} [{tag}] → "{result.get("selectedOption", "")}"'
        if action == "check":
            return f"OK: check {ref} [{tag}] checked={result.get('checked')}"
        if action == "upload":
            files = result.get("files") or []
            return f"OK: upload {ref} [{tag}] {len(files)} file(s): {', '.join(str(f) for f in files)}"
        if action == "hover":
            return f"OK: hover {ref} [{tag}] @ ({result.get('x')},{result.get('y')})"
        url_info = f", url={result.get('url', '')}" if result.get("url") else ""
        return f"OK: {action} {ref} [{tag}]{url_info}"
    error = result.get("error", "action failed")
    return f"FAIL: {action} {ref} — {error}"


def format_changes(changes: dict[str, Any] | None) -> str:
    if not changes:
        return ""
    parts = []
    if changes.get("url_changed"):
        parts.append("url changed")
    delta = changes.get("element_delta", 0)
    if delta:
        parts.append(f"refs {'+' if delta > 0 else ''}{delta}")
    text_delta = changes.get("visible_delta", 0)
    if text_delta:
        parts.append(f"text {'+' if text_delta > 0 else ''}{text_delta}")
    return " | ".join(parts) if parts else "no visible change"


def format_error(error: str, *, recovery: str = "") -> str:
    base = f"ERROR: {error}"
    if recovery:
        base += f". Try: {recovery}"
    return base


def format_fetch_result(response: dict[str, Any] | None) -> str:
    if not response:
        return "ERROR: fetch failed"
    status = response.get("status", "?")
    ok = response.get("ok", False)
    text = str(response.get("text") or "")
    if len(text) > 3000:
        text = text[:3000] + "...[truncated]"
    return f"HTTP {status} {'OK' if ok else 'FAIL'}\n{text}"


def format_wait_result(satisfied: bool, *, condition: str = "", value: str = "") -> str:
    if satisfied:
        return f"OK: wait satisfied ({condition}={value or 'true'})"
    return f"TIMEOUT: {condition} not satisfied"


def emit_agent(output: str) -> int:
    print(output)
    return 0


def emit_agent_error(error: str, *, recovery: str = "") -> int:
    print(format_error(error, recovery=recovery))
    return 1
