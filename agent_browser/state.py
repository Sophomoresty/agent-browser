from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from typing import Any

from .config import BINDINGS_FILE, BRIDGE_STATE_FILE, EVENTS_FILE, LEASES_FILE, OWNERSHIP_FILE, REFS_FILE, STATE_DIR


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, value: Any) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_bridge_state() -> dict[str, Any]:
    return read_json(BRIDGE_STATE_FILE, {})


def write_bridge_state(value: dict[str, Any]) -> None:
    write_json(BRIDGE_STATE_FILE, value)


def read_owned_tabs() -> list[str]:
    return read_json(OWNERSHIP_FILE, [])


def write_owned_tabs(value: list[str]) -> None:
    write_json(OWNERSHIP_FILE, value)


def add_owned_tabs(values: list[str]) -> None:
    current = read_owned_tabs()
    merged = list(dict.fromkeys([*current, *[v for v in values if v]]))
    write_owned_tabs(merged)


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


@contextmanager
def lease_file_lock():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = LEASES_FILE.with_suffix(LEASES_FILE.suffix + ".lock")
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _write_leases_unlocked(value: dict[str, Any]) -> None:
    leases = value.get("leases") if isinstance(value, dict) else []
    if not isinstance(leases, list):
        leases = []
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "leases": leases}, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=LEASES_FILE.name + ".", suffix=".tmp", dir=str(STATE_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, LEASES_FILE)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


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
