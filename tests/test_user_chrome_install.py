from __future__ import annotations

import json
from pathlib import Path

from agent_browser.user_chrome_bundle import install


def test_install_writes_agent_browser_bundle_and_compatibility_hosts(tmp_path, monkeypatch):
    host_dir = tmp_path / "native-hosts"
    monkeypatch.setattr(install, "_native_host_dir", lambda: host_dir)
    home = tmp_path / "user-chrome"

    first = install.install(home)
    assert first["product"] == "Agent Browser"
    assert first["nativeHost"] == "com.agentbrowser.user_chrome"
    assert len(first["nativeHosts"]) == 1
    manifest = json.loads((home / "extension/manifest.json").read_text())
    assert manifest["name"] == "Agent Browser"
    assert (home / "runtime/bridge.py").is_file()
    assert (home / "native-host").stat().st_mode & 0o111
    assert (
        json.loads((host_dir / "com.agentbrowser.user_chrome.json").read_text())["name"]
        == "com.agentbrowser.user_chrome"
    )
    assert not (host_dir / "com.br.agent_browser.json").exists()
    assert not (host_dir / "com.tmwd.agent_browser.json").exists()

    second = install.install(home)
    assert second["backup"]
    assert Path(second["backup"]).is_dir()
    assert (home / "installation.json").read_text().find('"productName": "Agent Browser"') >= 0


def test_install_migrates_previous_home_once_without_socket_files(tmp_path, monkeypatch):
    host_dir = tmp_path / "native-hosts"
    monkeypatch.setattr(install, "_native_host_dir", lambda: host_dir)
    legacy = tmp_path / "previous"
    (legacy / "extension").mkdir(parents=True)
    (legacy / "runtime").mkdir()
    (legacy / "extension/old.txt").write_text("old", encoding="utf-8")
    (legacy / "bridge.sock").write_text("stale", encoding="utf-8")
    monkeypatch.setattr(install, "LEGACY_HOME", legacy)
    home = tmp_path / "new"

    result = install.install(home)
    assert result["migrationApplied"] is True
    assert not (home / "bridge.sock").exists()
    assert (home / "extension/manifest.json").is_file()
