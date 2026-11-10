from __future__ import annotations

import json
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent_browser import state_db
from agent_browser.config import (
    BRIDGE_STATE_FILE,
    LEASES_FILE,
    OWNERSHIP_FILE,
    SESSION_ID,
    STATE_DIR,
)
from agent_browser.identity import session_source


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def migrate_legacy_state() -> None:
    """Back up v1 JSON state and register its tabs as unowned legacy targets.

    Existing Chrome tabs are never closed or silently adopted. SQLite is the
    only v2 source of truth after this idempotent migration.
    """
    state_db.register_session(SESSION_ID, session_source())
    if state_db.get_meta("legacy_json_migration"):
        return

    timestamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup_dir = STATE_DIR / "migration-backups" / f"v1-{timestamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for path in (BRIDGE_STATE_FILE, OWNERSHIP_FILE, LEASES_FILE, STATE_DIR / "bindings.json", STATE_DIR / "observe-refs.json", STATE_DIR / "events.json"):
        if not path.is_file():
            continue
        shutil.copy2(path, backup_dir / path.name)
        copied.append(path.name)

    sessions_dir = STATE_DIR / "sessions"
    session_manifest: list[dict[str, Any]] = []
    if sessions_dir.is_dir():
        for entry in sorted(sessions_dir.iterdir()):
            if not entry.is_dir():
                continue
            files = sorted(str(path.relative_to(entry)) for path in entry.rglob("*") if path.is_file())
            session_manifest.append({"sessionId": entry.name, "files": files})

    legacy_leases = read_json(LEASES_FILE, {"leases": []})
    legacy_owned = read_json(OWNERSHIP_FILE, [])
    targets: dict[str, dict[str, Any]] = {}
    for item in legacy_leases.get("leases", []) if isinstance(legacy_leases, dict) else []:
        if not isinstance(item, dict) or not item.get("targetId"):
            continue
        targets[str(item["targetId"])] = {**item, "source": "target-leases.json", "legacyUnowned": True}
    for target_id in legacy_owned if isinstance(legacy_owned, list) else []:
        if target_id:
            targets.setdefault(str(target_id), {"targetId": str(target_id), "source": "owned-tabs.json", "legacyUnowned": True})
    legacy_count = state_db.import_legacy_targets(list(targets.values()))
    write_json(
        backup_dir / "manifest.json",
        {
            "version": 1,
            "createdAt": timestamp,
            "copiedFiles": copied,
            "sessions": session_manifest,
            "legacyTargets": legacy_count,
            "policy": "tabs-preserved-unowned",
        },
    )
    state_db.set_meta("legacy_json_migration", str(backup_dir))


def read_bridge_state() -> dict[str, Any]:
    return read_json(BRIDGE_STATE_FILE, {})


def write_bridge_state(value: dict[str, Any]) -> None:
    write_json(BRIDGE_STATE_FILE, value)


def read_owned_tabs(session_id: str = SESSION_ID) -> list[str]:
    return state_db.read_owned_tabs(session_id)


def write_owned_tabs(value: list[str], session_id: str = SESSION_ID) -> None:
    state_db.write_owned_tabs(value, session_id)


def add_owned_tabs(values: list[str], session_id: str = SESSION_ID) -> None:
    state_db.add_owned_tabs(values, session_id)


def read_leases() -> dict[str, Any]:
    return state_db.read_leases()


def _read_leases_unlocked() -> dict[str, Any]:
    return read_leases()


def write_leases(value: dict[str, Any]) -> None:
    leases = value.get("leases") if isinstance(value, dict) else []
    state_db.replace_leases([item for item in leases if isinstance(item, dict)] if isinstance(leases, list) else [])


def _write_leases_unlocked(value: dict[str, Any]) -> None:
    write_leases(value)


@contextmanager
def state_file_lock(_path: Path) -> Iterator[None]:
    # Compatibility shim. All v2 state mutations are already serialized by
    # BEGIN IMMEDIATE transactions in state_db.
    yield


@contextmanager
def lease_file_lock() -> Iterator[None]:
    yield


def upsert_lease(lease: dict[str, Any]) -> dict[str, Any]:
    return state_db.upsert_lease(lease)


def touch_lease(lease_id: str, owner: str) -> dict[str, Any] | None:
    return state_db.touch_lease(lease_id, owner)


def remove_lease(
    *,
    lease_id: str | None = None,
    target_id: str | None = None,
    owner: str | None = None,
    purpose: str | None = None,
    port: int | None = None,
) -> list[dict[str, Any]]:
    return state_db.remove_lease(
        lease_id=lease_id,
        target_id=target_id,
        owner=owner,
        purpose=purpose,
        port=port,
    )


def prune_expired_leases(
    now: float, owner: str | None = None, port: int | None = None
) -> tuple[set[str], set[str]]:
    return state_db.prune_expired_leases(now, owner, port)


def read_bindings() -> dict[str, Any]:
    return state_db.read_session_state("bindings", {})


def write_bindings(value: dict[str, Any]) -> None:
    state_db.write_session_state("bindings", value)


def _refs_kind(port: int | None) -> str:
    return f"refs:{int(port)}" if port is not None else "refs"


def read_refs(*, port: int | None = None) -> dict[str, Any]:
    return state_db.read_session_state(_refs_kind(port), {})


def write_refs(value: dict[str, Any], *, port: int | None = None) -> None:
    payload = dict(value)
    if port is not None:
        payload["port"] = int(port)
    state_db.write_session_state(_refs_kind(port), payload)


def read_events() -> dict[str, Any]:
    return state_db.read_events()


def write_events(value: dict[str, Any]) -> None:
    # Kept for callers that replace the event stream. Normal writes use
    # append_event, which is atomic across processes.
    existing = state_db.read_events().get("events", [])
    if existing:
        raise RuntimeError("write_events replacement is unsupported in SQLite state; use append_event")
    for item in value.get("events", []) if isinstance(value, dict) else []:
        if isinstance(item, dict):
            state_db.append_event(str(item.get("kind") or "event"), {k: v for k, v in item.items() if k not in {"seq", "kind"}})


def append_event(kind: str, payload: dict[str, Any] | None = None) -> int:
    return state_db.append_event(kind, payload)


def events_since(seq: int) -> list[dict[str, Any]]:
    return state_db.events_since(seq)


def state_database_info() -> dict[str, Any]:
    return state_db.database_info()


def legacy_target(target_id: str) -> dict[str, Any] | None:
    return state_db.legacy_target(target_id)


def mark_legacy_target_adopted(target_id: str) -> None:
    state_db.mark_legacy_target_adopted(target_id)


def list_sessions() -> list[dict[str, Any]]:
    return state_db.list_sessions()


def delete_session(session_id: str) -> None:
    state_db.delete_session(session_id)
