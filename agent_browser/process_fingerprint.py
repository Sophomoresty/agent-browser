"""Process fingerprint and session-ID derivation for tab isolation.

Session-based ownership model: each ab invocation belongs to a session
identified by AB_SESSION_ID. When unset, derive_session_id() walks the
process tree to find a stable codex/claude ancestor and synthesizes a
session-id that stays constant across multiple ab calls in the same agent.

ppid fingerprint is retained for diagnostics only — it is no longer used
as a lease ownership key.
"""
from __future__ import annotations

import os
from pathlib import Path

from agent_browser.identity import derive_session_id as derive_session_id


def _read_proc_starttime(pid: int) -> int | None:
    """Read the 22nd field of /proc/<pid>/stat (process start time in clock
    ticks since boot). Returns None if the process is gone."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rparen = data.rfind(")")
    if rparen < 0:
        return None
    fields = data[rparen + 1 :].split()
    if len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def fingerprint() -> tuple[int, int]:
    """Return (ppid, ppid_start_ticks). Falls back to (pid, 0) if /proc fails.

    Override with AB_OWNER_PPID for testing or unusual launchers.
    Retained for diagnostic fields in lease records.
    """
    override = os.environ.get("AB_OWNER_PPID")
    if override:
        try:
            ppid = int(override)
            start = _read_proc_starttime(ppid) or 0
            return (ppid, start)
        except ValueError:
            pass
    ppid = os.getppid()
    start = _read_proc_starttime(ppid)
    if start is None:
        return (os.getpid(), 0)
    return (ppid, start)


def fingerprint_str() -> str:
    """Stable string form — diagnostic only, not a lease key."""
    ppid, start = fingerprint()
    return f"ppid-{ppid}@{start}"


def session_owner_str() -> str:
    """Lease owner key — purely session-based, no ppid dependency."""
    from agent_browser.identity import resolve_session_id

    return f"session-{resolve_session_id()}"


def is_alive(ppid: int, start_ticks: int) -> bool:
    """Return True if the process identified by (ppid, start_ticks) is still
    alive AND has the same start time. Retained for diagnostics."""
    if ppid <= 0:
        return False
    current = _read_proc_starttime(ppid)
    if current is None:
        return False
    return not (start_ticks and current != start_ticks)


def lease_is_alive(lease: dict) -> bool:
    """Check liveness from a lease dict — diagnostic/legacy use only."""
    try:
        ppid = int(lease.get("ownerPpid") or 0)
        start = int(lease.get("ownerPpidStart") or 0)
    except (TypeError, ValueError):
        return True
    if not ppid:
        return True
    return is_alive(ppid, start)
