"""Exercise macOS bundle publication with mock signing and temporary profiles."""

import json
import os
import plistlib
import shutil
import struct
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_browser import bridge_paths
from agent_browser import darwin_chrome as mac


@pytest.mark.parametrize("asset", [mac.ICON_ASSET, mac.ICON_ASSET.with_name("agent-browser-icon.png")])
def test_dock_artwork_fills_the_system_mask(asset):
    """Transparent margins make macOS place the artwork on a second gray tile."""
    from PIL import Image

    with Image.open(asset) as image:
        image.load()
        assert image.width == image.height >= 1024
        if "A" in image.getbands():
            assert image.getchannel("A").getextrema() == (255, 255)


def test_small_dock_icons_use_png_representations():
    """AppKit adds a gray frame at small sizes when it selects the legacy ARGB entries."""
    data = mac.ICON_ASSET.read_bytes()
    entries = {}
    offset = 8
    while offset < len(data):
        kind, size = struct.unpack_from(">4sI", data, offset)
        assert 8 <= size <= len(data) - offset
        entries[kind] = data[offset + 8 : offset + 16]
        offset += size
    for kind in (b"ic11", b"ic12"):  # 16pt and 32pt at 2x
        assert entries[kind] == b"\x89PNG\r\n\x1a\n"
    for kind in (b"ic04", b"ic05"):
        assert not entries.get(kind, b"").startswith(b"ARGB")


def _bundle(path, bundle_id, version="1.2", name="Chrome"):
    exe = path / "Contents/MacOS/Google Chrome"
    exe.parent.mkdir(parents=True)
    (path / "Contents/Resources").mkdir(parents=True)
    exe.write_bytes(b"fixture")
    info = dict(
        CFBundleIdentifier=bundle_id,
        CFBundleName=name,
        CFBundleDisplayName=name,
        CFBundleIconName="AppIcon",
        CFBundleIconFile="app.icns",
        CFBundleExecutable=exe.name,
        CFBundleShortVersionString=version,
    )
    (path / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    versions = path / mac.FRAMEWORK / "Versions"
    (versions / version).mkdir(parents=True)
    (versions / "0.1").mkdir()
    (versions / "Current").symlink_to(version)


@pytest.fixture
def apps(tmp_path, monkeypatch):
    monkeypatch.setattr(mac, "IS_DARWIN", True)
    for key, filename in [
        ("SRC_APP", "Google Chrome.app"),
        ("LEGACY_APP", "AB Test Chrome.app"),
        ("DST_APP", "Agent Chrome.app"),
    ]:
        monkeypatch.setattr(mac, key, tmp_path.resolve() / filename)
    _bundle(mac.SRC_APP, "com.google.Chrome")
    _bundle(mac.LEGACY_APP, mac.BUNDLE_ID)

    def run(*args):
        if args[0] == "/usr/bin/ditto":
            shutil.copytree(args[1], args[2], symlinks=True)

    calls = Mock(side_effect=run)
    monkeypatch.setattr(mac, "_run", calls)
    return calls


def test_migration_prunes_copy_only_and_preserves_identity(apps):
    result = mac.ensure_test_chrome_app()
    assert result["ok"] and result["copied"]
    info = mac._info(mac.DST_APP)
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "Agent Chrome"
    assert info["CFBundleIdentifier"] == mac.BUNDLE_ID
    assert "CFBundleIconName" not in info and info["CFBundleIconFile"] == "app.icns"
    assert mac.test_chrome_binary() == Path(result["binary"])
    assert apps.call_args_list[0].args[1] == str(mac.LEGACY_APP)
    for src in (mac.SRC_APP, mac.LEGACY_APP):
        assert (src / mac.FRAMEWORK / "Versions/0.1").is_dir()
        assert mac._info(src)["CFBundleName"] == "Chrome"
        assert mac._info(src)["CFBundleIconName"] == "AppIcon"
    assert not (mac.DST_APP / mac.FRAMEWORK / "Versions/0.1").exists()
    assert (mac.DST_APP / "Contents/Resources/app.icns").read_bytes() == mac.ICON_ASSET.read_bytes()
    assert [c.args[1] for c in apps.call_args_list[1:]] == ["--verify", "--force", "--verify", "-f"]
    assert "--deep" not in apps.call_args_list[2].args
    apps.reset_mock()
    assert mac.ensure_test_chrome_app()["copied"] is False
    assert apps.call_count == 1 and apps.call_args.args[1] == "--verify"


@pytest.mark.parametrize("stale", ["catalog", "filename", "content", "missing"])
def test_same_version_repairs_the_effective_icon_once(apps, stale):
    _bundle(mac.DST_APP, mac.BUNDLE_ID, name=mac.APP_NAME)
    info = mac._info(mac.DST_APP)
    if stale != "catalog":
        del info["CFBundleIconName"]
    if stale == "filename":
        info["CFBundleIconFile"] = "old.icns"
    (mac.DST_APP / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    icon = mac.DST_APP / "Contents/Resources/app.icns"
    if stale != "missing":
        icon.write_bytes(b"old" if stale == "content" else mac.ICON_ASSET.read_bytes())

    result = mac.ensure_test_chrome_app()
    assert result["ok"] and result["copied"] and result["signed"]
    info = mac._info(mac.DST_APP)
    assert "CFBundleIconName" not in info and info["CFBundleIconFile"] == icon.name
    assert icon.read_bytes() == mac.ICON_ASSET.read_bytes()
    assert mac._info(mac.SRC_APP)["CFBundleIconName"] == "AppIcon"
    assert mac.ensure_test_chrome_app()["copied"] is False


def test_registration_refreshes_copied_bundle_timestamp(apps):
    # ditto preserves the source directory timestamp even when its icon changes.
    os.utime(mac.LEGACY_APP, (1, 1))
    run = apps.side_effect
    registered = []

    def capture(*args):
        if args[0] == mac.REGISTER:
            registered.append(Path(args[-1]).stat().st_mtime)
        run(*args)

    apps.side_effect = capture
    assert mac.ensure_test_chrome_app()["ok"]
    assert len(registered) == 1 and registered[0] > 1
    assert mac.LEGACY_APP.stat().st_mtime == 1
    assert mac.ensure_test_chrome_app()["copied"] is False
    assert mac.DST_APP.stat().st_mtime == registered[0]


@pytest.mark.parametrize("fail", ["--force", "--verify", "-f"])
def test_failed_update_keeps_previous_bundle(apps, fail):
    _bundle(mac.DST_APP, mac.BUNDLE_ID, "1.1", mac.APP_NAME)
    run = apps.side_effect

    def fail_once(*args):
        if args[1] == fail and Path(args[-1]).suffix == ".app":
            apps.side_effect = run
            raise RuntimeError("mock failure")
        run(*args)

    apps.side_effect = fail_once
    assert not mac.ensure_test_chrome_app()["ok"]
    assert mac._info(mac.DST_APP)["CFBundleShortVersionString"] == "1.1"
    assert mac.LEGACY_APP.is_dir()


@pytest.mark.parametrize("symlink", [True, False])
def test_foreign_destination_is_untouched(apps, symlink):
    if symlink:
        mac.DST_APP.symlink_to(mac.SRC_APP)
    else:
        _bundle(mac.DST_APP, "other.app")
    assert not mac.ensure_test_chrome_app()["ok"]
    assert mac.DST_APP.exists()
    apps.assert_not_called()


def test_registration_failure_cannot_be_ignored(monkeypatch, apps):
    monkeypatch.setattr(bridge_paths, "IS_DARWIN", True)
    monkeypatch.delenv("AGENT_BROWSER_CHROME_BINARY", raising=False)
    _bundle(mac.DST_APP, mac.BUNDLE_ID)
    monkeypatch.setattr(mac, "ensure_test_chrome_app", lambda: {"ok": False})
    assert bridge_paths.find_chrome_binary() is None


def test_no_global_show_or_hide(monkeypatch, apps):
    runner = Mock(side_effect=AssertionError)
    monkeypatch.setattr(mac.subprocess, "run", runner)
    assert not mac.set_app_foreground(True)["ok"]
    assert not mac.set_app_foreground(False, pid=0)["ok"]
    runner.assert_not_called()


def test_profile_read_failure_is_non_destructive(tmp_path):
    local = tmp_path / "Local State"
    prefs = tmp_path / "Default/Preferences"
    prefs.parent.mkdir()
    local.write_text('{"other":1}')
    prefs.write_text("{")
    assert not mac.set_profile_display_name(tmp_path)["ok"]
    assert local.read_text() == '{"other":1}' and prefs.read_text() == "{"
    local.write_text("{")
    prefs.write_text("{}")
    assert not mac.set_profile_display_name(tmp_path)["ok"]
    assert local.read_text() == "{" and prefs.read_text() == "{}"
    local.write_text('{"other":1}')
    assert mac.set_profile_display_name(tmp_path)["ok"]
    assert json.loads(local.read_text())["other"] == 1
    assert json.loads(prefs.read_text())["profile"]["name"] == mac.APP_NAME
