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


def _same_bundle(source: Path, destination: Path) -> bool:
    """Opening the installation in Finder or running Python must not invalidate it."""
    if destination.is_symlink() or not destination.is_dir():
        return False

    def files(root: Path) -> set[Path]:
        return {
            path.relative_to(root)
            for path in root.rglob("*")
            if path.name != ".DS_Store"
            and "__pycache__" not in path.relative_to(root).parts
            and (path.is_symlink() or not path.is_dir())
        }

    names = files(source)
    return names == files(destination) and all(
        not (destination / name).is_symlink()
        and (destination / name).is_file()
        and (destination / name).read_bytes() == (source / name).read_bytes()
        for name in names
    )


def _copy_directory(source: Path, destination: Path) -> None:
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    staged = staging / destination.name
    try:
        shutil.copytree(source, staged, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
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
    parent = home.parent / ".agent-browser-user-chrome-backups"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=parent))
    for path in existing:
        if not path.exists():
            continue
        target = backup / path.name
        if path.is_dir() and not path.is_symlink():
            shutil.copytree(path, target)
        else:
            shutil.copy2(path, target)
    return backup


def _file_matches(path: Path, text: str, mode: int) -> bool:
    return (
        not path.is_symlink()
        and path.is_file()
        and stat.S_IMODE(path.stat().st_mode) == mode
        and path.read_bytes() == text.encode()
    )


def _publish(path: Path, text: str, mode: int) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(text.encode())
            tmp.close()
            os.chmod(tmp.name, mode)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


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
    mode_changed = stat.S_IMODE(root.stat().st_mode) != 0o700
    if mode_changed:
        os.chmod(root, 0o700)
    extension = root / "extension"
    runtime = root / "runtime"
    extension_changed = not _same_bundle(BUNDLE_ROOT / "extension", extension)
    runtime_changed = not _same_bundle(BUNDLE_ROOT / "runtime", runtime)

    python = os.environ.get("AGENT_BROWSER_USER_CHROME_PYTHON", sys.executable)
    native_host = root / "native-host"
    host_script = (
        "#!/bin/sh\n"
        f"export AGENT_BROWSER_USER_CHROME_HOME={json.dumps(str(root))}\n"
        f'exec {json.dumps(python)} {json.dumps(str(runtime / "bridge.py"))} native "$@"\n'
    )
    start_mcp = root / "start-mcp"
    mcp_script = (
        "#!/bin/sh\n"
        f"export AGENT_BROWSER_USER_CHROME_HOME={json.dumps(str(root))}\n"
        f'exec {json.dumps(python)} {json.dumps(str(runtime / "bridge.py"))} mcp "$@"\n'
    )

    installation_path = root / "installation.json"
    previous: dict[str, Any] = {}
    try:
        previous = json.loads(installation_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if not isinstance(previous, dict):
        previous = {}
    # A previous installation's ID may point at a different extension.
    extension_id = DEFAULT_EXTENSION_ID
    files = [(native_host, host_script, 0o700), (start_mcp, mcp_script, 0o700)]
    hosts: list[Path] = []
    stale: list[Path] = []
    host_dir = _native_host_dir()
    if host_dir is not None:
        host_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = host_dir / f"{HOST_NAME}.json"
        files.append((path, json.dumps(_native_manifest(HOST_NAME, native_host, extension_id), indent=2) + "\n", 0o600))
        hosts.append(path)
        for name in STALE_HOST_NAMES:
            old = host_dir / f"{name}.json"
            if old.is_file() or old.is_symlink():
                stale.append(old)
    installation = {
        **previous,
        "productName": "Agent Browser",
        "version": json.loads((BUNDLE_ROOT / "extension/manifest.json").read_text(encoding="utf-8"))["version"],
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
    files.append((installation_path, json.dumps(installation, ensure_ascii=False, indent=2) + "\n", 0o600))
    updates = [entry for entry in files if not _file_matches(*entry)]
    changed = extension_changed or runtime_changed or bool(updates or stale)
    backup = _backup(root) if changed else None
    if extension_changed:
        _copy_directory(BUNDLE_ROOT / "extension", extension)
    if runtime_changed:
        _copy_directory(BUNDLE_ROOT / "runtime", runtime)
    for entry in updates:
        _publish(*entry)
    for old in stale:
        old.unlink(missing_ok=True)
    return {
        "ok": True,
        "product": "Agent Browser",
        "home": str(root),
        "extension": str(extension),
        "nativeHost": HOST_NAME,
        "nativeHosts": [str(path) for path in hosts],
        "extensionId": extension_id,
        "extensionVersion": installation["version"],
        **({"backup": str(backup)} if backup else {}),
        "migrationApplied": migrated,
        "changed": changed or mode_changed or migrated,
        "reloadRequired": extension_changed,
    }
