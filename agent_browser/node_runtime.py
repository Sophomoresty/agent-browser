from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from .config import STATE_DIR

_WS_READY: bool = False


def node_modules_dir() -> Path:
    return STATE_DIR / "node_modules"


def ensure_ws() -> Path:
    """Install the `ws` package next to live-bridge.cjs so Node can require it.

    Global `npm install -g ws` is not enough: Node does not resolve global
    modules unless NODE_PATH is set.
    """
    global _WS_READY
    dest = node_modules_dir() / "ws"
    if (dest / "package.json").is_file():
        _WS_READY = True
        return dest
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["npm", "install", "ws", "--prefix", str(STATE_DIR), "--no-fund", "--no-audit"],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if proc.returncode != 0 or not (dest / "package.json").is_file():
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "npm install ws failed")
    _WS_READY = True
    return dest


def node_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    ensure_ws()
    env = os.environ.copy()
    if extra:
        env.update(extra)
    nm = str(node_modules_dir())
    existing = env.get("NODE_PATH") or ""
    env["NODE_PATH"] = nm if not existing else nm + os.pathsep + existing
    return env


def node_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    kwargs.setdefault("env", node_env())
    return subprocess.run(args, **kwargs)
