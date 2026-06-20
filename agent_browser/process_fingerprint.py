"""Process fingerprint for cross-conversation tab isolation.

Each Codex conversation invokes `ab` as a child of its own conversation
process. We use the parent pid plus the parent's start time as a stable
"who am I" identifier so:

- multiple `ab` calls in the same conversation share one fingerprint
  (and therefore one lease, one tab),
- different conversations get different fingerprints (different pids),
- pid-reuse after a conversation exits cannot collide because the
  start time disambiguates.

Linux/WSL only -- reads /proc directly. No environment variables required.
"""
from __future__ import annotations

import os
from pathlib import Path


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
    """Stable string form for use as a lease owner."""
    ppid, start = fingerprint()
    return f"ppid-{ppid}@{start}"


def session_owner_str() -> str:
    """Stable owner string for managed-Chrome leases in the current CLI session.

    Multiple Codex calls inside one conversation share the same parent-process
    fingerprint. When `AB_SESSION_ID` is set to a non-default value we append a
    session suffix so independent browser flows under the same conversation do
    not steal each other's sticky tab / lease.
    """
    owner = fingerprint_str()
    try:
        from agent_browser.config import sanitize_session_id
    except Exception:
        return owner
    session_id = sanitize_session_id(os.environ.get("AB_SESSION_ID"))
    if session_id and session_id != "default":
        return f"{owner}#session-{session_id}"
    return owner


def is_alive(ppid: int, start_ticks: int) -> bool:
    """Return True if the process identified by (ppid, start_ticks) is still
    alive AND has the same start time. A different start time means pid was
    reused -- treat as dead."""
    if ppid <= 0:
        return False
    current = _read_proc_starttime(ppid)
    if current is None:
        return False
    if start_ticks and current != start_ticks:
        return False
    return True


def lease_is_alive(lease: dict) -> bool:
    """Check liveness from a lease dict that carries ownerPpid + ownerPpidStart."""
    try:
        ppid = int(lease.get("ownerPpid") or 0)
        start = int(lease.get("ownerPpidStart") or 0)
    except (TypeError, ValueError):
        return True
    if not ppid:
        return True
    return is_alive(ppid, start)
