from __future__ import annotations

import json
from pathlib import Path

from agent_browser.user_chrome_bundle import install


def test_install_writes_agent_browser_bundle_and_one_native_host(tmp_path, monkeypatch):
    host_dir = tmp_path / "native-hosts"
    monkeypatch.setattr(install, "_native_host_dir", lambda: host_dir)
    home = tmp_path / "user-chrome"

    first = install.install(home)
    assert first["product"] == "Agent Browser"
    assert "backup" not in first
    assert first["nativeHost"] == "com.agentbrowser.user_chrome"
    assert len(first["nativeHosts"]) == 1
    manifest = json.loads((home / "extension/manifest.json").read_text())
    assert first["extensionVersion"] == manifest["version"]
    assert manifest["name"] == "Agent Browser"
    assert (home / "runtime/bridge.py").is_file()
    assert (home / "native-host").stat().st_mode & 0o111
    assert (
        json.loads((host_dir / "com.agentbrowser.user_chrome.json").read_text())["name"]
        == "com.agentbrowser.user_chrome"
    )
    assert not (host_dir / "com.br.agent_browser.json").exists()
    assert not (host_dir / "com.tmwd.agent_browser.json").exists()

    (home / "installation.json").write_text(json.dumps({"extensionId": "a" * 32}))
    second = install.install(home)
    assert second["backup"]
    assert Path(second["backup"]).is_dir()
    assert json.loads((Path(second["backup"]) / "installation.json").read_text())["extensionId"] == "a" * 32
    current = json.loads((home / "installation.json").read_text())
    assert current["productName"] == "Agent Browser"
    assert current["extensionId"] == second["extensionId"] == install.DEFAULT_EXTENSION_ID
    native = json.loads((host_dir / "com.agentbrowser.user_chrome.json").read_text())
    assert native["allowed_origins"] == [f"chrome-extension://{install.DEFAULT_EXTENSION_ID}/"]


def test_install_migrates_previous_home_once_without_socket_files(tmp_path, monkeypatch):
    host_dir = tmp_path / "native-hosts"
    monkeypatch.setattr(install, "_native_host_dir", lambda: host_dir)
    legacy = tmp_path / "previous"
    (legacy / "extension").mkdir(parents=True)
    (legacy / "runtime").mkdir()
    (legacy / "extension/old.txt").write_text("old", encoding="utf-8")
    (legacy / "installation.json").write_text("null", encoding="utf-8")
    (legacy / "bridge.sock").write_text("stale", encoding="utf-8")
    monkeypatch.setattr(install, "LEGACY_HOME", legacy)
    home = tmp_path / "new"

    result = install.install(home)
    assert result["migrationApplied"] is True
    assert not (home / "bridge.sock").exists()
    assert (home / "extension/manifest.json").is_file()


def test_repeated_setup_leaves_the_live_extension_and_host_untouched(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts"
    monkeypatch.setattr(install, "_native_host_dir", lambda: hosts)
    home = tmp_path / "bridge"
    first = install.install(home)
    assert first["reloadRequired"] and first["changed"]
    # The SDK creates bytecode after the first call. It is not a package change.
    cache = home / "runtime/__pycache__"
    cache.mkdir(exist_ok=True)
    (cache / "client.cpython-312.pyc").write_bytes(b"cache")
    (home / "extension/.DS_Store").write_bytes(b"Finder state")
    watched = [
        home / x for x in ("extension", "extension/background.js", "runtime", "native-host", "installation.json")
    ]
    watched.append(Path(first["nativeHosts"][0]))
    before = [(f.stat().st_ino, f.stat().st_mtime_ns) for f in watched]
    again = install.install(home)
    assert not again["reloadRequired"] and not again["changed"] and "backup" not in again
    assert before == [(f.stat().st_ino, f.stat().st_mtime_ns) for f in watched]
    home.chmod(0o755)
    repaired = install.install(home)
    assert repaired["changed"] and not repaired["reloadRequired"] and "backup" not in repaired
    assert home.stat().st_mode & 0o777 == 0o700


def test_setup_repairs_only_the_changed_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "_native_host_dir", lambda: tmp_path / "hosts")
    home = tmp_path / "bridge"
    first = install.install(home)
    manifest = Path(first["nativeHosts"][0])
    ext = home / "extension"
    inode = ext.stat().st_ino
    manifest.unlink()
    (home / "runtime/client.py").write_text("outdated")
    repair = install.install(home)
    assert repair["changed"] and not repair["reloadRequired"]
    assert ext.stat().st_ino == inode and manifest.is_file()
    assert (Path(repair["backup"]) / "runtime/client.py").read_text() == "outdated"
    assert (home / "runtime/client.py").read_bytes() == (install.BUNDLE_ROOT / "runtime/client.py").read_bytes()
    (ext / "background.js").write_text("old extension")
    repaired = install.install(home)
    assert repaired["changed"] and repaired["reloadRequired"]
    assert (ext / "background.js").read_bytes() == (install.BUNDLE_ROOT / "extension/background.js").read_bytes()
    assert not install.install(home)["changed"]
