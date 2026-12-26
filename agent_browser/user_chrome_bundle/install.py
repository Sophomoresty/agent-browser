"""Install the bundled Agent Browser user Chrome bridge and native messaging hosts."""

from __future__ import annotations

import json
import os
import platform
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HOST_NAME = "com.agentbrowser.user_chrome"
LEGACY_HOME = Path.home() / ".tmwd"
STALE_HOST_NAMES = ("com.br.agent_browser", "com.tmwd.agent_browser")
DEFAULT_EXTENSION_ID = "pmdoflapdkcfhfpaplfhldlkjlboialj"
BUNDLE_ROOT = Path(__file__).resolve().parent


def user_chrome_home(home: Path | None = None) -> Path:
    if home is not None:
        return home.expanduser()
    return Path(
        os.environ.get(
            "AGENT_BROWSER_USER_CHROME_HOME",
            str(Path.home() / ".agent-browser"),
        )
    ).expanduser()


def _migrate_previous_home(root: Path) -> bool:
    if root.exists() or not LEGACY_HOME.is_dir():
        return False
    root.mkdir(mode=0o700, parents=True)
    skip = {"bridge.sock", "broker.lock", "profiles.tmp"}
    for source in LEGACY_HOME.iterdir():
        if source.name in skip:
            continue
        target = root / source.name
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, target, symlinks=True)
        else:
            shutil.copy2(source, target, follow_symlinks=False)
    return True


def _native_host_dir() -> Path | None:
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library/Application Support/Google/Chrome/NativeMessagingHosts"
    if system == "Linux":
        return Path.home() / ".config/google-chrome/NativeMessagingHosts"
    return None


def _copy_directory(source: Path, destination: Path) -> None:
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    staged = staging / destination.name
    try:
        shutil.copytree(source, staged)
        if destination.exists() or destination.is_symlink():
            if destination.is_symlink() or not destination.is_dir():
                destination.unlink()
            else:
                shutil.rmtree(destination)
        staged.rename(destination)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _backup(home: Path) -> Path | None:
    existing = [home / name for name in ("extension", "runtime", "native-host", "start-mcp", "installation.json")]
    if not any(path.exists() for path in existing):
        return None
    backup = home.parent / ".agent-browser-user-chrome-backups" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    backup.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path in existing:
        if not path.exists():
            continue
        target = backup / path.name
        if path.is_dir() and not path.is_symlink():
            shutil.copytree(path, target)
        else:
            shutil.copy2(path, target)
    return backup


def _write_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)


def _native_manifest(host_name: str, native_host: Path, extension_id: str) -> dict[str, Any]:
    return {
        "name": host_name,
        "description": "Agent Browser user Chrome bridge",
        "path": str(native_host),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id}/"],
    }


def install(home: Path | None = None) -> dict[str, Any]:
    root = user_chrome_home(home)
    migrated = _migrate_previous_home(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    backup = _backup(root)
    extension = root / "extension"
    runtime = root / "runtime"
    _copy_directory(BUNDLE_ROOT / "extension", extension)
    _copy_directory(BUNDLE_ROOT / "runtime", runtime)

    python = os.environ.get("AGENT_BROWSER_USER_CHROME_PYTHON", sys.executable)
    native_host = root / "native-host"
    _write_executable(
        native_host,
        "#!/bin/sh\n"
        f"export AGENT_BROWSER_USER_CHROME_HOME={json.dumps(str(root))}\n"
        f'exec {json.dumps(python)} {json.dumps(str(runtime / "bridge.py"))} native "$@"\n',
    )
    start_mcp = root / "start-mcp"
    _write_executable(
        start_mcp,
        "#!/bin/sh\n"
        f"export AGENT_BROWSER_USER_CHROME_HOME={json.dumps(str(root))}\n"
        f'exec {json.dumps(python)} {json.dumps(str(runtime / "bridge.py"))} mcp "$@"\n',
    )

    installation_path = root / "installation.json"
    previous: dict[str, Any] = {}
    try:
        previous = json.loads(installation_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if not isinstance(previous, dict):
        previous = {}
    # setup always replaces the extension with the bundled, fixed-key build.
    # A previous installation's ID may point at a different extension.
    extension_id = DEFAULT_EXTENSION_ID
    hosts: list[Path] = []
    host_dir = _native_host_dir()
    if host_dir is not None:
        host_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = host_dir / f"{HOST_NAME}.json"
        path.write_text(json.dumps(_native_manifest(HOST_NAME, native_host, extension_id), indent=2) + "\n")
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        hosts.append(path)
        for name in STALE_HOST_NAMES:
            (host_dir / f"{name}.json").unlink(missing_ok=True)
    installation = {
        **previous,
        "productName": "Agent Browser",
        "version": "3.0.1",
        "extensionId": extension_id,
        "extensionPath": str(extension),
        "nativeManifest": str(hosts[0]) if hosts else None,
        "nativeHost": HOST_NAME,
        "nativeRegistered": bool(hosts),
        "python": python,
        "home": str(root),
    }
    installation.pop("legacyNativeManifest", None)
    installation.pop("legacyNativeManifests", None)
    installation_path.write_text(json.dumps(installation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    installation_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return {
        "ok": True,
        "product": "Agent Browser",
        "home": str(root),
        "extension": str(extension),
        "nativeHost": HOST_NAME,
        "nativeHosts": [str(path) for path in hosts],
        "extensionId": extension_id,
        **({"backup": str(backup)} if backup else {}),
        "migrationApplied": migrated,
        "reloadRequired": True,
    }
