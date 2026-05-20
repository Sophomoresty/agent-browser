#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

_NAMESPACE: dict[str, object] | None = None


def _load_namespace() -> dict[str, object]:
    global _NAMESPACE
    if _NAMESPACE is not None:
        return _NAMESPACE
    root = Path(__file__).resolve().parent
    runtime_root = root / "agent_browser" / "runtime"
    module_order = (
        "runtime_site_core.py",
        "instrumentation_daemon_site.py",
        "page_bridge_commands.py",
        "tasks_parser_entrypoint.py",
    )
    parts = [runtime_root / name for name in module_order]
    missing = [str(part) for part in parts if not part.exists()]
    if missing:
        raise RuntimeError(f"missing agent-browser runtime modules: {missing}")
    ns: dict[str, object] = {"__name__": "agent_browser_runtime", "__file__": str(Path(__file__).resolve()), "__package__": ""}
    for part in parts:
        exec(compile(part.read_text(encoding="utf-8"), str(part), "exec"), ns)
    _NAMESPACE = ns
    return ns


def main() -> int:
    fn = _load_namespace()["main"]
    return int(fn() or 0)  # type: ignore[misc]


if __name__ == "__main__":
    raise SystemExit(main())
