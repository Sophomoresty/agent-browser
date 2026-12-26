"""Dedicated macOS app bundle for managed Chrome so it is not Google Chrome."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .config import CHROME_PROFILE, HOME, IS_DARWIN

APP_NAME = "Agent Chrome"
BUNDLE_ID = "com.agentbrowser.testchrome"
SRC_APP = Path("/Applications/Google Chrome.app")
DST_APP = HOME / "Applications" / f"{APP_NAME}.app"
PROFILE_DISPLAY_NAME = APP_NAME
LEGACY_APP = HOME / "Applications/AB Test Chrome.app"
FRAMEWORK = Path("Contents/Frameworks/Google Chrome Framework.framework")
ICON_ASSET = Path(__file__).with_name("assets") / "agent-browser.icns"
ICON_FILE = "app.icns"
REGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"


def test_chrome_app() -> Path:
    return DST_APP


def test_chrome_binary() -> Path | None:
    cand = DST_APP / "Contents/MacOS/Google Chrome"
    return cand if cand.is_file() else None


def _info(app: Path) -> dict[str, Any]:
    path = app / "Contents/Info.plist"
    if app.is_symlink() or path.resolve() != app.resolve() / "Contents/Info.plist":
        raise ValueError(f"unexpected app link: {app}")
    info = plistlib.loads(path.read_bytes())
    if not isinstance(info, dict) or info.get("CFBundleExecutable") != "Google Chrome":
        raise ValueError(f"unexpected app metadata: {app}")
    return info


def _run(*args: str) -> None:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=180)
    if proc.returncode:
        raise RuntimeError(f"{Path(args[0]).name}: {proc.stderr.strip() or proc.stdout.strip() or proc.returncode}")


def _verify(path: Path) -> None:
    _run("/usr/bin/codesign", "--verify", "--deep", "--strict", "--all-architectures", str(path))


def _prepare(source: Path, app: Path, version: str) -> None:
    _run("/usr/bin/ditto", str(source), str(app))
    info = _info(app)
    if info.get("CFBundleShortVersionString") != version:
        raise ValueError("Chrome changed during copy")
    binary = app / "Contents/MacOS/Google Chrome"
    if (
        not binary.is_file()
        or binary.resolve() != binary.absolute()
        or binary.samefile(source / "Contents/MacOS/Google Chrome")
    ):
        raise ValueError("unsafe staged executable")
    # Chrome retains older builds. Keep the current, independently signed
    # framework intact and prune outdated siblings only in this private copy.
    versions = app / FRAMEWORK / "Versions"
    current = versions / "Current"
    if (
        versions.resolve() != versions.absolute()
        or not current.is_symlink()
        or current.resolve(strict=True) != versions / version
    ):
        raise ValueError("unexpected Chrome framework layout")
    for item in versions.iterdir():
        if item.name not in ("Current", version):
            if item.is_symlink() or not item.is_dir() or not all(n.isdigit() for n in item.name.split(".")):
                raise ValueError("unknown Chrome framework entry")
            shutil.rmtree(item)
    _verify(app / FRAMEWORK)
    if not ICON_ASSET.is_file():
        raise ValueError(f"missing Agent Chrome icon: {ICON_ASSET}")
    resources = app / "Contents/Resources"
    resources.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ICON_ASSET, resources / ICON_FILE)
    # Chrome's named icon in Assets.car takes priority over the copied ICNS in the Dock.
    info.pop("CFBundleIconName", None)
    info.update(
        CFBundleName=APP_NAME, CFBundleDisplayName=APP_NAME, CFBundleIdentifier=BUNDLE_ID, CFBundleIconFile=ICON_FILE
    )
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
    _run("/usr/bin/codesign", "--force", "--sign", "-", str(app))
    _verify(app)


def _install() -> dict[str, Any]:
    src = _info(SRC_APP)
    version = src.get("CFBundleShortVersionString")
    if (
        src.get("CFBundleIdentifier") != "com.google.Chrome"
        or not isinstance(version, str)
        or not all(n.isdigit() for n in version.split("."))
    ):
        raise ValueError("unexpected source Chrome")
    dest = _info(DST_APP) if DST_APP.exists() or DST_APP.is_symlink() else {}
    if dest and dest.get("CFBundleIdentifier") != BUNDLE_ID:
        raise ValueError(f"refusing to replace unrelated app: {DST_APP}")
    result = {
        "ok": True,
        "app": str(DST_APP),
        "version": version,
        "binary": str(DST_APP / "Contents/MacOS/Google Chrome"),
    }
    icon = DST_APP / "Contents/Resources" / ICON_FILE
    if (
        dest.get("CFBundleShortVersionString") == version
        and test_chrome_binary()
        and dest.get("CFBundleDisplayName") == dest.get("CFBundleName") == APP_NAME
        and "CFBundleIconName" not in dest
        and dest.get("CFBundleIconFile") == ICON_FILE
        and icon.is_file()
        and not icon.is_symlink()
        and icon.read_bytes() == ICON_ASSET.read_bytes()
    ):
        _verify(DST_APP)
        return {**result, "copied": False}

    source = SRC_APP
    if not dest and LEGACY_APP.is_dir() and not LEGACY_APP.is_symlink():
        old = _info(LEGACY_APP)
        if old.get("CFBundleIdentifier") == BUNDLE_ID and old.get("CFBundleShortVersionString") == version:
            source = LEGACY_APP

    staging = Path(tempfile.mkdtemp(prefix=".agent-chrome-", dir=DST_APP.parent))
    app, backup = staging / DST_APP.name, staging / "previous.app"
    try:
        _prepare(source, app, version)
        if dest:
            DST_APP.rename(backup)
        try:
            app.rename(DST_APP)
            # ditto preserves Chrome's directory mtime. Invalidate the cached
            # icon at this path before registering the newly signed bundle.
            os.utime(DST_APP)
            _run(REGISTER, "-f", str(DST_APP))
        except Exception:
            if not app.exists():
                DST_APP.rename(app)
            if backup.exists():
                backup.rename(DST_APP)
                _run(REGISTER, "-f", str(DST_APP))
            elif source == LEGACY_APP:
                _run(REGISTER, "-f", str(LEGACY_APP))
            raise
    except Exception:
        # Retain the previous app even if the filesystem rejected rollback.
        if not backup.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(staging, ignore_errors=True)
    return {**result, "copied": True, "signed": True}


def ensure_test_chrome_app() -> dict[str, Any]:
    """Serialize upgrades and publish only a verified, registered managed app."""
    if not IS_DARWIN:
        return {"ok": False, "error": "not darwin"}
    import fcntl

    try:
        DST_APP.parent.mkdir(parents=True, exist_ok=True)
        directory = os.open(DST_APP.parent, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            return _install()
        finally:
            os.close(directory)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, plistlib.InvalidFileException) as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__}


def set_app_foreground(visible: bool, *, pid: int | None = None) -> dict[str, Any]:
    """All instances share one bundle ID. Always target a single process."""
    if not IS_DARWIN or not isinstance(pid, int) or pid <= 0:
        return {"ok": False, "error": "a managed macOS browser pid is required"}
    want_pid = pid
    script = f"""
ObjC.import("AppKit");
const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier({json.dumps(BUNDLE_ID)});
const n = Number(apps.count);
if (n === 0) {{ throw new Error("Agent Chrome is not running"); }}
const wantPid = {want_pid};
let matched = 0;
let hidden = true;
for (let i = 0; i < n; i++) {{
  const a = apps.objectAtIndex(i);
  const appPid = Number(a.processIdentifier);
  if (appPid !== wantPid) {{ continue; }}
  matched += 1;
  if ({json.dumps(visible)}) {{
    // JXA exposes unhide as false, not a function. performSelector
    // is what actually unhides. 2026-10-05 h9.
    a.performSelector($.NSSelectorFromString("unhide"));
    a.activateWithOptions($.NSApplicationActivateIgnoringOtherApps);
    delay(0.3);
    hidden = Boolean(a.isHidden);
  }} else {{
    a.performSelector($.NSSelectorFromString("hide"));
    hidden = Boolean(a.isHidden);
  }}
}}
if (matched === 0) {{ throw new Error("Agent Chrome pid " + wantPid + " is not running"); }}
hidden;
"""
    proc = subprocess.run(
        ["osascript", "-l", "JavaScript"],
        input=script,
        capture_output=True,
        text=True,
        timeout=8,
    )
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return {
            "ok": False,
            "visible": None,
            "error": err or out or "osascript failed",
            "transport": "nsrunningapplication",
        }
    now_hidden = out.lower() in {"true", "1"}
    ok = out.lower() in {"true", "1", "false", "0"} and now_hidden != visible
    return {
        "ok": ok,
        "visible": visible,
        "hidden": now_hidden,
        "transport": "nsrunningapplication",
        "raw": out,
        **({} if ok else {"error": "visibility not confirmed"}),
    }


def set_profile_display_name(profile: Path | None = None, name: str = PROFILE_DISPLAY_NAME) -> dict[str, Any]:
    root = Path(profile or CHROME_PROFILE)
    local_state = root / "Local State"
    prefs_path = root / "Default" / "Preferences"
    try:
        root.mkdir(parents=True, exist_ok=True)
        updates = {}
        for path in (local_state, prefs_path):
            if path.is_symlink():
                raise ValueError("unexpected profile symlink")
            if path == prefs_path and not path.exists():
                continue
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            names = data.setdefault("profile", {})
            fields = {"name": name}
            if path == local_state:
                names = names.setdefault("info_cache", {}).setdefault("Default", {})
                fields["shortcut_name"] = name
            if not isinstance(names, dict):
                raise ValueError("invalid profile metadata")
            if any(names.get(k) != v for k, v in fields.items()):
                names.update(fields)
                updates[path] = data
        # Read both files before publishing any change. Never truncate a profile.
        for path, data in updates.items():
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                try:
                    tmp.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
                    tmp.close()
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
    except (AttributeError, OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "name": name, "localState": str(local_state)}
