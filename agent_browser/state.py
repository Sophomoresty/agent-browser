from __future__ import annotations

import json
from typing import Any

from .config import BINDINGS_FILE, BRIDGE_STATE_FILE, EVENTS_FILE, OWNERSHIP_FILE, REFS_FILE, STATE_DIR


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
