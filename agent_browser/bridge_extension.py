from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from .bridge_paths import IS_DARWIN, _windows_loadable_pair, _wsl_access_path, _wsl_to_windows_path
from .config import CHROME_BINARY_ROOT, EXTENSION_DIR, LIVE_PORT, STATE_DIR


def _health_file() -> Path:
    return STATE_DIR / "extension-health.json"


def _read_extension_health() -> dict[str, Any]:
    path = _health_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def set_extension_health(port: int, *, ok: bool, error: str | None = None) -> None:
    data = _read_extension_health()
    key = str(int(port))
    if ok:
        data.pop(key, None)
    else:
        data[key] = {"ok": False, "error": error or "extension_load_failed"}
    path = _health_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extension_port_unhealthy(port: int) -> bool:
    item = _read_extension_health().get(str(int(port)))
    return isinstance(item, dict) and item.get("ok") is False


def _extension_bridge_config(port: int = LIVE_PORT, label: str = "managed") -> str:
    ws = f"ws://127.0.0.1:{port}"
    probe = f"http://127.0.0.1:{port}"
    config = {"label": label, "ws_url": ws, "probe_url": probe}
    return "self.AGENT_BROWSER_BRIDGE_CONFIG = " + json.dumps(config, ensure_ascii=False, indent=2) + ";\n"


def _sanitize_extension_identity(directory: Path) -> dict[str, Any]:
    patched: list[str] = []
    old_tokens = [
        "T" + "MWD CDP Bridge",
        "T" + "MWD-WS",
        "T" + "MWD",
        "TM" + "WebDriver",
        "ljq" + "_driver",
        "ljq" + "-ind",
        "t" + "mwd-self-reload",
        "t" + "mwd-ws-probe",
        "t" + "mwd-ws-keepalive",
    ]
    replacements = {
        old_tokens[0]: "Agent Browser Bridge",
        old_tokens[1]: "AgentBrowser-WS",
        old_tokens[2]: "AgentBrowser",
        old_tokens[3]: "Agent Browser Bridge",
        old_tokens[4]: "agent_browser",
        old_tokens[5]: "agent-browser-ind",
        old_tokens[6]: "agent-browser-self-reload",
        old_tokens[7]: "agent-browser-ws-probe",
        old_tokens[8]: "agent-browser-ws-keepalive",
    }
    try:
        for name in ("manifest.json", "background.js", "content.js", "disable_dialogs.js", "popup.html", "popup.js"):
            path = directory / name
            if not path.exists() or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            new = text
            for old, repl in replacements.items():
                new = new.replace(old, repl)
            if new != text:
                path.write_text(new, encoding="utf-8")
                patched.append(name)
        manifest = directory / "manifest.json"
        if manifest.exists():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                changed = False
                if data.get("name") != "Agent Browser Bridge":
                    data["name"] = "Agent Browser Bridge"
                    changed = True
                if data.get("description") != "Managed Chrome bridge for agent browser tasks":
                    data["description"] = "Managed Chrome bridge for agent browser tasks"
                    changed = True
                action = data.setdefault("action", {})
                if isinstance(action, dict) and action.get("default_title") != "Agent Browser Bridge":
                    action["default_title"] = "Agent Browser Bridge"
                    changed = True
                if changed:
                    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    if "manifest.json" not in patched:
                        patched.append("manifest.json")
            except Exception:
                pass
        return {"ok": True, "patched": patched}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "patched": patched}


def _patch_extension_runtime_config(directory: Path, port: int = LIVE_PORT, label: str = "managed") -> dict[str, Any]:
    patched: list[str] = []
    try:
        bg = directory / "background.js"
        if bg.exists():
            text = bg.read_text(encoding="utf-8")
            ws = f"ws://127.0.0.1:{port}"
            probe = f"http://127.0.0.1:{port}"
            import_line = "try { importScripts('bridge_config.js'); } catch (e) { self.AGENT_BROWSER_BRIDGE_CONFIG = self.AGENT_BROWSER_BRIDGE_CONFIG || {}; }\n"
            new = text
            if "importScripts('bridge_config.js')" not in new:
                new = import_line + new
            ws_expr = f"(self.AGENT_BROWSER_BRIDGE_CONFIG && self.AGENT_BROWSER_BRIDGE_CONFIG.ws_url) || '{ws}'"
            probe_expr = (
                f"(self.AGENT_BROWSER_BRIDGE_CONFIG && self.AGENT_BROWSER_BRIDGE_CONFIG.probe_url) || '{probe}'"
            )
            new = re.sub(r"const\s+WS_URL\s*=\s*[^;]+;", f"const WS_URL = {ws_expr};", new)
            new = re.sub(
                r"await\s+fetch\(\s*(?:'http://127\.0\.0\.1:\d+'|\(self\.AGENT_BROWSER_BRIDGE_CONFIG\s*&&\s*self\.AGENT_BROWSER_BRIDGE_CONFIG\.probe_url\)\s*\|\|\s*'http://127\.0\.0\.1:\d+')\s*,\s*\{\s*signal:\s*ctrl\.signal\s*\}\s*\);",
                f"await fetch({probe_expr}, {{ signal: ctrl.signal }});",
                new,
            )
            if new != text:
                bg.write_text(new, encoding="utf-8")
                patched.append("background.js")
        cfg = directory / "bridge_config.js"
        desired = _extension_bridge_config(port, label=label)
        if not cfg.exists() or cfg.read_text(encoding="utf-8", errors="replace") != desired:
            cfg.write_text(desired, encoding="utf-8")
            patched.append("bridge_config.js")
        return {"ok": True, "patched": patched, "port": port}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "patched": patched, "port": port}


def extension_status(port: int) -> dict[str, Any]:
    """Inspect only. Synchronizing or patching extension files belongs to bridge-up."""
    mirror = STATE_DIR / "managed-extension"
    installed = IS_DARWIN and mirror.exists()
    directory = mirror if installed else EXTENSION_DIR
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        worker = manifest.get("background", {}).get("service_worker")
        if not worker or not (directory / worker).is_file():
            raise ValueError("missing extension worker")
    except (OSError, ValueError, AttributeError, TypeError):
        return {"ok": False, "installed": installed, "error": "extension_manifest_unavailable"}
    if extension_port_unhealthy(port):
        return {"ok": False, "installed": installed, "error": "extension_load_failed"}
    return {"ok": True, "installed": installed, "source": "mirror" if installed else "package"}


def _windows_extension_dir() -> dict[str, Any]:
    if IS_DARWIN:
        dest = STATE_DIR / "managed-extension"
        sync = _sync_extension_dir(dest)
        exists = dest.is_dir() and (dest / "manifest.json").exists()
        return {
            "ok": exists and bool(sync.get("ok")),
            "windows_path": str(dest),
            "wsl_path": str(dest),
            "source": "darwin",
            "manifest": str(dest / "manifest.json"),
            "synced": sync,
            "error": None if exists and sync.get("ok") else sync.get("error") or "extension manifest missing",
        }
    env = os.environ.get("AGENT_BROWSER_EXTENSION_WINDOWS_DIR")
    if env:
        win, wsl = _windows_loadable_pair(env)
        if not win or not wsl:
            return _extension_mirror_dir(
                metadata_error="AGENT_BROWSER_EXTENSION_WINDOWS_DIR is not Windows-loadable; using managed mirror"
            )
        sync = _sync_extension_dir(wsl)
        exists = bool(wsl and wsl.is_dir() and (wsl / "manifest.json").exists())
        return {
            "ok": exists and bool(sync.get("ok")),
            "windows_path": win,
            "wsl_path": str(wsl),
            "source": "env",
            "manifest": str(wsl / "manifest.json"),
            "synced": sync,
            "error": None if exists and sync.get("ok") else sync.get("error") or "extension manifest missing",
        }
    metadata = STATE_DIR / "managed-extension-state.json"
    metadata_error = None
    if metadata.exists():
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
            win_path, win_wsl = _windows_loadable_pair(data.get("windows_managed_dir"))
            meta_wsl = Path(data["windows_managed_dir_wsl"]) if data.get("windows_managed_dir_wsl") else None
            dest = meta_wsl or win_wsl
            if win_path and dest:
                sync = _sync_extension_dir(dest)
                exists = dest.is_dir() and (dest / "manifest.json").exists()
                return {
                    "ok": exists and bool(sync.get("ok")),
                    "windows_path": win_path,
                    "wsl_path": str(dest),
                    "source": "metadata",
                    "manifest": str(dest / "manifest.json"),
                    "synced": sync,
                    "error": None if exists and sync.get("ok") else sync.get("error") or "extension manifest missing",
                }
            metadata_error = "managed extension metadata did not contain a Windows-loadable path"
        except Exception as exc:
            metadata_error = str(exc)
    return _extension_mirror_dir(metadata_error=metadata_error)


def _extension_mirror_dir(*, metadata_error: str | None = None) -> dict[str, Any]:
    chrome_root = _wsl_access_path(CHROME_BINARY_ROOT)
    mirror = (chrome_root.parent if chrome_root else STATE_DIR) / "managed-extension"
    metadata = STATE_DIR / "managed-extension-state.json"
    if EXTENSION_DIR.is_dir():
        sync = _sync_extension_dir(mirror)
        converted_mirror = _wsl_to_windows_path(mirror)
        exists = bool(converted_mirror and mirror.is_dir() and (mirror / "manifest.json").exists())
        metadata.parent.mkdir(parents=True, exist_ok=True)
        if converted_mirror:
            metadata.write_text(
                json.dumps(
                    {
                        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "source_dir": str(EXTENSION_DIR),
                        "managed_dir": str(EXTENSION_DIR),
                        "windows_managed_dir": converted_mirror,
                        "windows_managed_dir_wsl": str(mirror),
                        "bridge": {
                            "label": "managed",
                            "ws_url": f"ws://127.0.0.1:{LIVE_PORT}",
                            "probe_url": f"http://127.0.0.1:{LIVE_PORT}",
                        },
                        "background_path": str(EXTENSION_DIR / "background.js"),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        return {
            "ok": exists and bool(sync.get("ok")),
            "windows_path": converted_mirror,
            "wsl_path": str(mirror),
            "source": "copied_mirror",
            "manifest": str(mirror / "manifest.json"),
            "synced": sync,
            "metadata_error": metadata_error,
            "error": None
            if exists and sync.get("ok")
            else sync.get("error") or "extension directory not loadable by Windows Chrome",
        }
    return {"ok": False, "error": "extension source missing", "source": str(EXTENSION_DIR)}


def _sync_extension_dir(destination: Path | None, label: str = "managed") -> dict[str, Any]:
    if destination is None:
        return {
            "ok": False,
            "error": "destination is not writable from WSL",
            "source": str(EXTENSION_DIR),
            "destination": None,
        }
    if not EXTENSION_DIR.is_dir():
        return {
            "ok": False,
            "error": "source extension missing",
            "source": str(EXTENSION_DIR),
            "destination": str(destination),
        }
    copied = 0
    try:
        destination.mkdir(parents=True, exist_ok=True)
        stale_metadata = destination / ".managed-bridge.json"
        if stale_metadata.exists():
            stale_metadata.unlink()
        for item in EXTENSION_DIR.iterdir():
            if item.name == ".managed-bridge.json" or not item.is_file():
                continue
            shutil.copy2(item, destination / item.name)
            copied += 1
        identity = _sanitize_extension_identity(destination)
        dest_config = _patch_extension_runtime_config(destination, label=label)
        return {
            "ok": bool(identity.get("ok") and dest_config.get("ok")),
            "copied": copied,
            "source": str(EXTENSION_DIR),
            "destination": str(destination),
            "identity": identity,
            "destinationConfig": dest_config,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "source": str(EXTENSION_DIR),
            "destination": str(destination),
            "copied": copied,
        }
