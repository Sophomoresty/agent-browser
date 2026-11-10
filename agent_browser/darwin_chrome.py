"""Dedicated macOS app bundle for managed Chrome so it is not Google Chrome."""

from __future__ import annotations

import json
import plistlib
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import CHROME_PROFILE, HOME, IS_DARWIN

APP_NAME = "AB Test Chrome"
BUNDLE_ID = "com.agentbrowser.testchrome"
SRC_APP = Path("/Applications/Google Chrome.app")
DST_APP = HOME / "Applications" / f"{APP_NAME}.app"
PROFILE_DISPLAY_NAME = "AB Test Chrome"


def test_chrome_app() -> Path:
    return DST_APP


def test_chrome_binary() -> Path | None:
    cand = DST_APP / "Contents/MacOS/Google Chrome"
    return cand if cand.is_file() else None


def _read_bundle_version(app: Path) -> str:
    info = app / "Contents/Info.plist"
    if not info.is_file():
        return ""
    try:
        data = plistlib.loads(info.read_bytes())
    except Exception:
        return ""
    return str(data.get("KSVersion") or data.get("CFBundleShortVersionString") or "")


def ensure_test_chrome_app() -> dict[str, Any]:
    """Copy Google Chrome into a separately named app so Dock/focus are isolated."""
    if not IS_DARWIN:
        return {"ok": False, "error": "not darwin"}
    if not SRC_APP.is_dir():
        return {"ok": False, "error": f"source chrome missing: {SRC_APP}"}
    src_ver = _read_bundle_version(SRC_APP)
    dst_ver = _read_bundle_version(DST_APP)
    dst_id = ""
    info_path = DST_APP / "Contents/Info.plist"
    if info_path.is_file():
        try:
            dst_id = str(plistlib.loads(info_path.read_bytes()).get("CFBundleIdentifier") or "")
        except Exception:
            dst_id = ""
    binary = test_chrome_binary()
    if binary and dst_ver == src_ver and dst_id == BUNDLE_ID:
        return {"ok": True, "app": str(DST_APP), "binary": str(binary), "version": dst_ver, "copied": False}

    DST_APP.parent.mkdir(parents=True, exist_ok=True)
    if DST_APP.exists():
        shutil.rmtree(DST_APP)
    proc = subprocess.run(["ditto", str(SRC_APP), str(DST_APP)], capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not (DST_APP / "Contents/Info.plist").is_file():
        return {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip() or "ditto failed"}

    info = plistlib.loads((DST_APP / "Contents/Info.plist").read_bytes())
    info["CFBundleName"] = APP_NAME
    info["CFBundleDisplayName"] = APP_NAME
    info["CFBundleIdentifier"] = BUNDLE_ID
    (DST_APP / "Contents/Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))

    sign = subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(DST_APP)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    lsregister = Path(
        "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
    )
    if lsregister.is_file():
        subprocess.run([str(lsregister), "-f", str(DST_APP)], capture_output=True, text=True, timeout=30)
    binary = test_chrome_binary()
    if not binary:
        return {"ok": False, "error": "copied app has no chrome binary", "sign": sign.stderr}
    return {
        "ok": True,
        "app": str(DST_APP),
        "binary": str(binary),
        "version": src_ver,
        "copied": True,
        "signed": sign.returncode == 0,
        "signError": None if sign.returncode == 0 else sign.stderr.strip(),
    }


def set_app_foreground(visible: bool, *, pid: int | None = None) -> dict[str, Any]:
    """Hide or show AB Test Chrome. Optional pid limits this to one process.

    Instances share com.agentbrowser.testchrome, so unlabeled hide/show must
    pass the managed Chrome pid or every instance window moves with it.
    """
    if not IS_DARWIN:
        return {"ok": False, "error": "not darwin"}
    want_pid = int(pid) if pid else 0
    script = f"""
ObjC.import("AppKit");
const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier({json.dumps(BUNDLE_ID)});
const n = Number(apps.count);
if (n === 0) {{ throw new Error("AB Test Chrome is not running"); }}
const wantPid = {want_pid};
let matched = 0;
let hidden = true;
for (let i = 0; i < n; i++) {{
  const a = apps.objectAtIndex(i);
  const appPid = Number(a.processIdentifier);
  if (wantPid && appPid !== wantPid) {{ continue; }}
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
if (wantPid && matched === 0) {{ throw new Error("AB Test Chrome pid " + wantPid + " is not running"); }}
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
        return {"ok": False, "visible": None, "error": err or out or "osascript failed", "transport": "nsrunningapplication"}
    now_hidden = out.lower() in {"true", "1"}
    ok = (not now_hidden) if visible else now_hidden
    return {
        "ok": ok or (not visible and out.lower() == "false"),
        "visible": visible,
        "hidden": now_hidden,
        "transport": "nsrunningapplication",
        "raw": out,
        "error": None if proc.returncode == 0 else err,
    }


def set_profile_display_name(profile: Path | None = None, name: str = PROFILE_DISPLAY_NAME) -> dict[str, Any]:
    root = Path(profile or CHROME_PROFILE)
    root.mkdir(parents=True, exist_ok=True)
    local_state = root / "Local State"
    data: dict[str, Any] = {}
    if local_state.is_file():
        try:
            data = json.loads(local_state.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    cache = data.setdefault("profile", {}).setdefault("info_cache", {}).setdefault("Default", {})
    cache["name"] = name
    cache["shortcut_name"] = name
    local_state.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    prefs_path = root / "Default" / "Preferences"
    if prefs_path.is_file():
        try:
            prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
            prefs.setdefault("profile", {})["name"] = name
            prefs_path.write_text(json.dumps(prefs, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        except Exception:
            pass
    return {"ok": True, "name": name, "localState": str(local_state)}


def frontmost_app() -> dict[str, Any]:
    """Bundle id + name of the currently frontmost app, for focus restore.

    Failure is reported honestly; callers must treat a failed read as
    "cannot restore" and keep going, never fabricate a focus state.
    """
    if not IS_DARWIN:
        return {"ok": False, "error": "not darwin"}
    script = """
ObjC.import("AppKit");
const fm = $.NSWorkspace.sharedWorkspace.frontmostApplication;
JSON.stringify({bundleId: fm.bundleIdentifier.js, pid: Number(fm.processIdentifier)});
"""
    proc = subprocess.run(
        ["osascript", "-l", "JavaScript"],
        input=script,
        capture_output=True,
        text=True,
        timeout=5,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or "").strip() or "osascript failed"}
    try:
        data = json.loads(out)
    except Exception:
        return {"ok": False, "error": "unparseable frontmost result", "raw": out}
    if not data.get("bundleId"):
        return {"ok": False, "error": "frontmost bundle id empty"}
    return {"ok": True, "bundleId": data["bundleId"], "pid": data.get("pid")}


def restore_frontmost(prev: dict[str, Any] | None) -> dict[str, Any]:
    """Re-activate the app that was frontmost before a Chrome launch.

    Window stays visible; only keyboard focus is returned. AB Test Chrome
    itself and loginwindow are not valid restore targets.
    """
    if not IS_DARWIN:
        return {"ok": False, "error": "not darwin"}
    if not prev or not prev.get("ok") or not prev.get("bundleId"):
        return {"ok": False, "error": "no previous frontmost recorded"}
    bundle = str(prev["bundleId"])
    if bundle == BUNDLE_ID:
        return {"ok": False, "error": "previous frontmost was AB Test Chrome itself"}
    script = f"""
ObjC.import("AppKit");
const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier({json.dumps(bundle)});
if (apps.count === 0) {{ "not_running" }} else {{
  const app = apps.objectAtIndex(0);
  app.activateWithOptions($.NSApplicationActivateIgnoringOtherApps);
  "activated";
}}
"""
    proc = subprocess.run(
        ["osascript", "-l", "JavaScript"],
        input=script,
        capture_output=True,
        text=True,
        timeout=5,
    )
    out = (proc.stdout or "").strip().strip('"')
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or "").strip() or "osascript failed"}
    if out != "activated":
        return {"ok": False, "error": f"restore target {bundle}: {out}"}
    return {"ok": True, "restored": bundle}
