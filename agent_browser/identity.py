from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Sequence
from pathlib import Path

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_AGENT_PROCESS_NAMES = re.compile(r"(?:codex(?:-cli)?|claude(?:-code)?|cc)", re.IGNORECASE)
_AGENT_ENV_KEYS = (
    ("CODEX_AGENT_ID", "codex-agent"),
    ("CODEX_THREAD_ID", "codex-thread"),
    ("CLAUDE_SESSION_ID", "claude"),
    ("CLAUDE_CODE_SESSION_ID", "claude"),
)


def validate_session_id(value: str) -> bool:
    return bool(SESSION_ID_RE.fullmatch(value.strip()))


def sanitize_session_id(value: str | None, *, fallback: str = "") -> str:
    raw = (value or "").strip()
    if validate_session_id(raw):
        return raw
    return fallback


def session_id_from_argv(argv: Sequence[str]) -> str | None:
    found: list[str] = []
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--session-id":
            if index + 1 >= len(argv):
                raise ValueError("--session-id requires a value")
            found.append(argv[index + 1])
            index += 2
            continue
        if item.startswith("--session-id="):
            found.append(item.split("=", 1)[1])
        index += 1
    if not found:
        return None
    if len(set(found)) != 1:
        raise ValueError("conflicting --session-id values")
    return found[0]


def _read_proc_starttime(pid: int) -> int | None:
    try:
        data = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rparen = data.rfind(")")
    fields = data[rparen + 1 :].split() if rparen >= 0 else []
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None


def _read_proc_identity(pid: int) -> tuple[str, int] | None:
    try:
        comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rparen = stat.rfind(")")
    fields = stat[rparen + 1 :].split() if rparen >= 0 else []
    try:
        return comm, int(fields[1])
    except (IndexError, ValueError):
        return None


def _stable_env_id(prefix: str, value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", value.strip()).strip("-")
    candidate = f"{prefix}-{cleaned}"
    if validate_session_id(candidate):
        return candidate
    digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:24]
    return f"{prefix}-{digest}"[:64]


def derive_session_id() -> str:
    for key, prefix in _AGENT_ENV_KEYS:
        value = os.environ.get(key, "").strip()
        if value:
            return _stable_env_id(prefix, value)

    current = os.getppid()
    visited: set[int] = set()
    try:
        while current > 1 and current not in visited:
            visited.add(current)
            identity = _read_proc_identity(current)
            if identity is None:
                break
            comm, parent = identity
            if _AGENT_PROCESS_NAMES.fullmatch(comm):
                start = _read_proc_starttime(current) or 0
                return _stable_env_id("proc", f"{comm}-{current}-{start}")
            if parent <= 1 or parent == current:
                break
            current = parent
    except (OSError, ValueError):
        pass

    parent = os.getppid()
    start = _read_proc_starttime(parent) or 0
    return f"proc-shell-{parent}-{start}"[:64]


def resolve_session_id(explicit: str | None = None) -> str:
    raw = explicit if explicit is not None else os.environ.get("AB_SESSION_ID", "")
    raw = raw.strip()
    if raw:
        if not validate_session_id(raw):
            raise ValueError(f"invalid session id {raw!r}; allowed chars [A-Za-z0-9_-], length 1-64")
        return raw
    return derive_session_id()


def session_source(explicit: str | None = None) -> str:
    if explicit:
        return "explicit"
    recorded = os.environ.get("AB_SESSION_SOURCE", "").strip()
    if recorded:
        return recorded
    if os.environ.get("AB_SESSION_ID", "").strip():
        return "explicit"
    for key, _prefix in _AGENT_ENV_KEYS:
        if os.environ.get(key, "").strip():
            return key.lower()
    return "process"
