from __future__ import annotations

import os
import re
import sys
from pathlib import Path

IS_DARWIN = sys.platform == "darwin"

from .config import CHROME_BINARY_ROOT

def find_chrome_binary() -> Path | None:
    env = os.environ.get("AGENT_BROWSER_CHROME_BINARY")
    if env:
        direct = Path(env)
        if direct.exists():
            return direct
        path = _wsl_access_path(env)
        if path and path.exists():
            return path
    if IS_DARWIN:
        from .darwin_chrome import ensure_test_chrome_app, test_chrome_binary

        ensure_test_chrome_app()
        dedicated = test_chrome_binary()
        if dedicated and dedicated.exists():
            return dedicated
        return None
    mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if mac.exists():
        return mac
    root = Path(CHROME_BINARY_ROOT)
    if root.is_dir():
        mac_cands = sorted(root.glob("*/chrome-mac-arm64/Google Chrome for Testing"), reverse=True)
        if mac_cands:
            return mac_cands[0]
        win_cands = sorted(root.glob("*/chrome-win64/chrome.exe"), reverse=True)
        if win_cands:
            return win_cands[0]
    wsl_root = _wsl_access_path(CHROME_BINARY_ROOT)
    if wsl_root:
        candidates = sorted(wsl_root.glob("*/chrome-win64/chrome.exe"), reverse=True)
        if candidates:
            return candidates[0]
    return None


def _is_drive_path(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", value))


def _wsl_to_windows_path(path: Path | str) -> str | None:
    s = str(path)
    if _is_drive_path(s):
        return s.replace("/", "\\")
    if s.startswith("/mnt/") and len(s) > 7 and s[6] == "/":
        drive = s[5].upper()
        rest = s[7:].replace("/", "\\")
        return f"{drive}:\\{rest}"
    return None


def windows_to_wsl_path(path: str) -> Path | None:
    value = path.replace("\\", "/")
    if len(value) >= 3 and value[1:3] == ":/":
        return Path(f"/mnt/{value[0].lower()}/{value[3:]}")
    return None


def _wsl_access_path(path: Path | str) -> Path | None:
    s = str(path)
    if _is_drive_path(s):
        return windows_to_wsl_path(s)
    return Path(s)


def _windows_loadable_pair(value: Path | str | None) -> tuple[str | None, Path | None]:
    """Return (windows_path, wsl_path) only for paths Windows Chrome can load."""
    if value is None:
        return None, None
    s = str(value)
    if _is_drive_path(s):
        win = s.replace("/", "\\")
        return win, windows_to_wsl_path(win)
    win = _wsl_to_windows_path(s)
    if win:
        return win, Path(s)
    return None, None


def _chrome_arg_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')

