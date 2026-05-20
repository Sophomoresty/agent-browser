#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

_NAMESPACE: dict[str, object] | None = None


def _load_namespace() -> dict[str, object]:
    global _NAMESPACE
    if _NAMESPACE is not None:
        return _NAMESPACE
    root = Path(__file__).resolve().parent
    parts = sorted((root / "vendor" / "legacy_ab_parts").glob("part_*.py"))
    ns: dict[str, object] = {"__name__": "agent_browser_legacy_split", "__file__": str(Path(__file__).resolve()), "__package__": ""}
    for part in parts:
        exec(compile(part.read_text(encoding="utf-8"), str(part), "exec"), ns)
    _NAMESPACE = ns
    return ns


def main() -> int:
    fn = _load_namespace()["main"]
    return int(fn() or 0)  # type: ignore[misc]


if __name__ == "__main__":
    raise SystemExit(main())
