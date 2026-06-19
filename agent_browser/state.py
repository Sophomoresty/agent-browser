from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from typing import Any

from .config import BINDINGS_FILE, BRIDGE_STATE_FILE, EVENTS_FILE, LEASES_FILE, OWNERSHIP_FILE, REFS_FILE, STATE_DIR


def migrate_legacy_state() -> None:
    """One-time cleanup of orphan refs/events/bindings left at the old global
    paths before per-session isolation. These files are ephemeral (sticky tab
    + element refs tied to a live bridge), so removing them is safe; leaving
    them only causes confusion. Guarded by a marker so startup stays IO-light.
    """
    marker = STATE_DIR / ".session-migration-done"
    if marker.exists():
        return
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        for name in ("observe-refs.json", "events.json", "bindings.json"):
            legacy = STATE_DIR / name
            # Only touch the legacy top-level file, never the per-session one.
            if legacy.is_file():
                legacy.unlink()
        marker.write_text("1\n", encoding="utf-8")
    except OSError:
        # Migration is best-effort; a failure must never block the CLI.
        pass


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_bridge_state() -> dict[str, Any]:
    return read_json(BRIDGE_STATE_FILE, {})


def write_bridge_state(value: dict[str, Any]) -> None:
    write_json(BRIDGE_STATE_FILE, value)


def read_owned_tabs() -> list[str]:
    return read_json(OWNERSHIP_FILE, [])


def write_owned_tabs(value: list[str]) -> None:
    # owned-tabs.json is global and written concurrently by multiple sessions,
    # so it needs the same flock + atomic-replace guard as leases.
    with state_file_lock(OWNERSHIP_FILE):
        _atomic_write_json(OWNERSHIP_FILE, list(value))


def add_owned_tabs(values: list[str]) -> None:
    # Read-modify-write must happen inside the lock or concurrent sessions
    # lose each other's just-registered tabs (tab leak / wrong-tab GC).
    with state_file_lock(OWNERSHIP_FILE):
        current = read_json(OWNERSHIP_FILE, [])
        if not isinstance(current, list):
            current = []
        merged = list(dict.fromkeys([*current, *[v for v in values if v]]))
        _atomic_write_json(OWNERSHIP_FILE, merged)


def read_leases() -> dict[str, Any]:
    data = _read_leases_unlocked()
    return data


def _read_leases_unlocked() -> dict[str, Any]:
    data = read_json(LEASES_FILE, {"version": 1, "leases": []})
    if isinstance(data, dict) and isinstance(data.get("leases"), list):
        return data
    return {"version": 1, "leases": []}


def write_leases(value: dict[str, Any]) -> None:
    with lease_file_lock():
        _write_leases_unlocked(value)


def _atomic_write_json(path, value: Any) -> None:
    """Crash-safe write: serialize to a temp file in the same dir, fsync, then
    atomically rename over the target. Callers must already hold the matching
    state_file_lock for the path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


@contextmanager
def state_file_lock(path):
    """Exclusive cross-process lock keyed on a state file (uses a sidecar
    .lock file so the lock survives atomic replaces of the target)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


@contextmanager
def lease_file_lock():
    with state_file_lock(LEASES_FILE):
        yield


def _write_leases_unlocked(value: dict[str, Any]) -> None:
    leases = value.get("leases") if isinstance(value, dict) else []
    if not isinstance(leases, list):
        leases = []
    _atomic_write_json(LEASES_FILE, {"version": 1, "leases": leases})


def upsert_lease(lease: dict[str, Any]) -> dict[str, Any]:
    with lease_file_lock():
        state = _read_leases_unlocked()
        leases = [item for item in state.get("leases", []) if isinstance(item, dict)]
        key = str(lease.get("leaseId") or "")
        target_id = str(lease.get("targetId") or "")
        kept = [
            item
            for item in leases
            if not (key and str(item.get("leaseId") or "") == key)
            and not (
                target_id
                and str(item.get("targetId") or "") == target_id
                and str(item.get("purpose") or "") == str(lease.get("purpose") or "")
            )
        ]
        kept.append(lease)
        _write_leases_unlocked({"leases": kept})
    return lease


def remove_lease(
    *, lease_id: str | None = None, target_id: str | None = None, owner: str | None = None, purpose: str | None = None
) -> list[dict[str, Any]]:
    with lease_file_lock():
        state = _read_leases_unlocked()
        removed: list[dict[str, Any]] = []
        kept: list[dict[str, Any]] = []
        for item in [it for it in state.get("leases", []) if isinstance(it, dict)]:
            matched = bool(lease_id and str(item.get("leaseId") or "") == lease_id) or bool(
                target_id and str(item.get("targetId") or "") == target_id
            )
            if matched and owner is not None:
                matched = str(item.get("owner") or "") == str(owner)
            if matched and purpose is not None:
                matched = str(item.get("purpose") or "") == str(purpose)
            if matched:
                removed.append(item)
            else:
                kept.append(item)
        _write_leases_unlocked({"leases": kept})
        return removed


def read_bindings() -> dict[str, Any]:
    return read_json(BINDINGS_FILE, {})


def write_bindings(value: dict[str, Any]) -> None:
    write_json(BINDINGS_FILE, value)


def read_refs() -> dict[str, Any]:
    return read_json(REFS_FILE, {})


def write_refs(value: dict[str, Any]) -> None:
    write_json(REFS_FILE, value)


def read_events() -> dict[str, Any]:
    return read_json(EVENTS_FILE, {"seq": 0, "events": []})


def write_events(value: dict[str, Any]) -> None:
    write_json(EVENTS_FILE, value)


def append_event(kind: str, payload: dict[str, Any] | None = None) -> int:
    state = read_events()
    seq = int(state.get("seq") or 0) + 1
    events = state.get("events") if isinstance(state.get("events"), list) else []
    events.append({"seq": seq, "kind": kind, **(payload or {})})
    state["seq"] = seq
    state["events"] = events[-2000:]
    write_events(state)
    return seq


def events_since(seq: int) -> list[dict[str, Any]]:
    events = read_events().get("events")
    if not isinstance(events, list):
        return []
    return [e for e in events if int(e.get("seq") or 0) > int(seq or 0)]
