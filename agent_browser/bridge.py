from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from . import cdp
from .config import (
    CDP_HTTP_PID_FILE,
    CDP_HTTP_SCRIPT,
    CHROME_BINARY_ROOT,
    CHROME_PORT,
    CHROME_PROFILE,
    EXTENSION_DIR,
    LIVE_PORT,
    MAX_OWNED_TABS,
    STATE_DIR,
)
from .state import add_owned_tabs, write_bridge_state

NODE_SHIM = r"""
const http = require('http');
const net = require('net');
const { URL } = require('url');
const listenPort = Number(process.env.CDP_HTTP_PORT || 19222);
const targetPort = Number(process.env.CDP_TARGET_PORT || 19221);
function proxyHttp(req, res) {
  const opts = {hostname:'127.0.0.1', port:targetPort, path:req.url, method:req.method, headers:req.headers};
  const pr = http.request(opts, (pres) => { res.writeHead(pres.statusCode || 502, pres.headers); pres.pipe(res); });
  pr.on('error', (e) => { res.writeHead(502, {'content-type':'application/json'}); res.end(JSON.stringify({ok:false,error:String(e)})); });
  req.pipe(pr);
}
const server = http.createServer(proxyHttp);
server.on('upgrade', (req, socket, head) => {
  const upstream = net.connect(targetPort, '127.0.0.1', () => {
    upstream.write(`${req.method} ${req.url} HTTP/${req.httpVersion}\r\n`);
    for (const [k,v] of Object.entries(req.headers)) upstream.write(`${k}: ${v}\r\n`);
    upstream.write('\r\n');
    if (head && head.length) upstream.write(head);
    upstream.pipe(socket); socket.pipe(upstream);
  });
  upstream.on('error', () => socket.destroy());
});
server.listen(listenPort, '127.0.0.1');
"""


def find_chrome_binary() -> Path | None:
    env = os.environ.get("AGENT_BROWSER_CHROME_BINARY")
    if env:
        path = _wsl_access_path(env)
        if path and path.exists():
            return path
    root = _wsl_access_path(CHROME_BINARY_ROOT)
    if not root:
        return None
    candidates = sorted(root.glob("*/chrome-win64/chrome.exe"), reverse=True)
    return candidates[0] if candidates else None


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


def _extension_bridge_config(port: int = LIVE_PORT) -> str:
    ws = f"ws://127.0.0.1:{port}"
    probe = f"http://127.0.0.1:{port}"
    config = {"label": "managed", "ws_url": ws, "probe_url": probe}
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


def _patch_extension_runtime_config(directory: Path, port: int = LIVE_PORT) -> dict[str, Any]:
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
        desired = _extension_bridge_config(port)
        if not cfg.exists() or cfg.read_text(encoding="utf-8", errors="replace") != desired:
            cfg.write_text(desired, encoding="utf-8")
            patched.append("bridge_config.js")
        return {"ok": True, "patched": patched, "port": port}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "patched": patched, "port": port}


def _windows_extension_dir() -> dict[str, Any]:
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


def _sync_extension_dir(destination: Path | None) -> dict[str, Any]:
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
    identity = _sanitize_extension_identity(EXTENSION_DIR)
    config = _patch_extension_runtime_config(EXTENSION_DIR)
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
        dest_config = _patch_extension_runtime_config(destination)
        return {
            "ok": bool(identity.get("ok") and config.get("ok") and dest_config.get("ok")),
            "copied": copied,
            "source": str(EXTENSION_DIR),
            "destination": str(destination),
            "identity": identity,
            "config": config,
            "destinationConfig": dest_config,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "source": str(EXTENSION_DIR),
            "destination": str(destination),
            "identity": identity,
            "config": config,
        }


def _pwsh(command: str, timeout: float = 20.0) -> dict[str, Any]:
    cmd = ["win-tool", "pwsh", "--", "-NoLogo", "-NoProfile", "-Command", command]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wrapper = json.loads(proc.stdout)
    except Exception:
        wrapper = {
            "ok": proc.returncode == 0,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "returncode": proc.returncode,
        }
    wrapper.setdefault("returncode", proc.returncode)
    wrapper.setdefault("stdout", proc.stdout)
    wrapper.setdefault("stderr", proc.stderr)
    return wrapper


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _parse_arg(command_line: str, name: str) -> str | None:
    match = re.search(rf"--{re.escape(name)}=(\"[^\"]+\"|\S+)", command_line)
    if not match:
        return None
    return match.group(1).strip('"')


def _is_windows_path(value: str | None) -> bool:
    return bool(value and re.match(r"^[A-Za-z]:\\", value) and not value.startswith("/"))


def chrome_launch_diagnostics(port: int = CHROME_PORT) -> dict[str, Any]:
    pattern = f"*remote-debugging-port={port}*"
    ps = (
        "$item = Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -eq 'chrome.exe' -and "
        f"$_.CommandLine -like {_ps_quote(pattern)} -and "
        "$_.CommandLine -like '*chrome-for-testing*' -and "
        "$_.CommandLine -notlike '*--type=*' } | "
        "Select-Object -First 1 ProcessId,CommandLine; "
        "if ($null -eq $item) { [Console]::Out.Write('{}') } "
        "else { $item | ConvertTo-Json -Compress }"
    )
    result = _pwsh(ps, timeout=12)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or result.get("stderr") or "windows process query failed"}
    try:
        item = json.loads(str(result.get("stdout") or "{}"))
    except Exception as exc:
        return {"ok": False, "error": f"process query returned non-json: {exc}", "stdout": result.get("stdout")}
    if not item:
        return {"ok": False, "error": "managed Chrome process not found", "port": port}
    cmdline = item.get("CommandLine") or ""
    profile = _parse_arg(cmdline, "user-data-dir")
    extension = _parse_arg(cmdline, "load-extension")
    linux_paths = [p for p in ("/home/", "/mnt/") if p in cmdline]
    doubled_drive_slash = bool(re.search(r"[A-Za-z]:\\\\", cmdline))
    checks = [
        {"name": "profile_arg_windows_path", "ok": _is_windows_path(profile), "value": profile},
        {"name": "extension_arg_windows_path", "ok": _is_windows_path(extension), "value": extension},
        {"name": "no_linux_path_in_launch_args", "ok": not linux_paths, "hits": linux_paths},
        {"name": "no_double_escaped_drive_slash", "ok": not doubled_drive_slash},
    ]
    agent_checks = [
        {
            "name": "automation_controlled_disabled_arg",
            "ok": "--disable-blink-features=AutomationControlled" in cmdline,
        },
        {"name": "window_size_arg", "ok": "--window-size=1920,1080" in cmdline},
    ]
    hidden_mode = "--window-position=-32000,-32000" in cmdline
    visibility_checks = [{"name": "offscreen_window_arg", "ok": hidden_mode, "required": False}]
    stealth_checks = [
        {
            "name": "stealth_disable_features_arg",
            "ok": "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter" in cmdline,
        },
        {"name": "disable_component_update_arg", "ok": "--disable-component-update" in cmdline},
        {"name": "disable_background_networking_arg", "ok": "--disable-background-networking" in cmdline},
    ]
    basic_ok = all(c["ok"] for c in checks)
    agent_ready = basic_ok and all(c["ok"] for c in agent_checks)
    stealth_ready = agent_ready and all(c["ok"] for c in stealth_checks)
    return {
        "ok": basic_ok,
        "agentReady": agent_ready,
        "stealthReady": stealth_ready,
        "missingAgentFlags": [c["name"] for c in agent_checks if not c["ok"]],
        "missingStealthFlags": [c["name"] for c in stealth_checks if not c["ok"]],
        "visibleMode": not hidden_mode,
        "port": port,
        "processId": item.get("ProcessId"),
        "profileArg": profile,
        "extensionArg": extension,
        "checks": [*checks, *agent_checks, *visibility_checks, *stealth_checks],
        "commandLine": cmdline,
    }


def _terminate_stale_managed_chrome(port: int) -> dict[str, Any]:
    pattern = f"*remote-debugging-port={port}*"
    ps = (
        "$items = Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -like {_ps_quote(pattern)} -and $_.CommandLine -like '*chrome-for-testing*' }}; "
        "$count = 0; "
        "foreach ($p in $items) { try { Invoke-CimMethod -InputObject $p -MethodName Terminate | Out-Null; $count++ } catch {} }; "
        "[Console]::Out.Write($count)"
    )
    result = _pwsh(ps, timeout=15)
    try:
        count = int(str(result.get("stdout", "")).strip())
    except Exception:
        count = 0
    return {"ok": bool(result.get("ok")), "terminated": count}


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def start_shim(listen_port: int, target_port: int = CHROME_PORT) -> dict[str, Any]:
    info = cdp.version(listen_port)
    if info:
        return {"ok": True, "already_running": True, "port": listen_port}
    if CDP_HTTP_PID_FILE.exists():
        try:
            old = int(CDP_HTTP_PID_FILE.read_text().strip())
            if pid_alive(old):
                os.kill(old, signal.SIGTERM)
        except Exception:
            pass
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    CDP_HTTP_SCRIPT.write_text(NODE_SHIM, encoding="utf-8")
    env = {**os.environ, "CDP_HTTP_PORT": str(listen_port), "CDP_TARGET_PORT": str(target_port)}
    proc = subprocess.Popen(
        ["node", str(CDP_HTTP_SCRIPT)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    CDP_HTTP_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    info = cdp.wait_version(listen_port, timeout=5)
    return {"ok": bool(info), "pid": proc.pid, "port": listen_port, "target_port": target_port}


def launch_chrome(
    port: int = CHROME_PORT, *, force_restart: bool = False, visible: bool = False, stealth: bool = False
) -> dict[str, Any]:
    chrome = find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "managed chrome binary not found", "searched": str(CHROME_BINARY_ROOT)}
    chrome_win = _wsl_to_windows_path(chrome)
    profile_win = _wsl_to_windows_path(CHROME_PROFILE)
    if not chrome_win or not profile_win:
        return {
            "ok": False,
            "error": "managed Chrome paths must be Windows-loadable /mnt/<drive> paths",
            "chrome_binary": str(chrome),
            "profile": str(CHROME_PROFILE),
        }
    profile_wsl = _wsl_access_path(CHROME_PROFILE)
    if not profile_wsl:
        return {
            "ok": False,
            "error": "managed Chrome profile path is not WSL-accessible",
            "profile": str(CHROME_PROFILE),
        }
    profile_wsl.mkdir(parents=True, exist_ok=True)
    extension = _windows_extension_dir()
    if not extension.get("ok"):
        return {
            "ok": False,
            "error": "managed extension is not Windows-loadable",
            "chrome_binary": chrome_win,
            "profile": profile_win,
            "extension": extension,
        }
    args = [
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_win}",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        "--window-size=1920,1080",
    ]
    if stealth:
        args.extend(
            [
                "--disable-features=AutomationControlled,OptimizationHints,Translate,MediaRouter",
                "--disable-component-update",
                "--disable-background-networking",
            ]
        )
    if not visible:
        args.append("--window-position=-32000,-32000")
    args.append(f"--load-extension={extension['windows_path']}")
    args.append("about:blank")
    terminated = (
        _terminate_stale_managed_chrome(port) if force_restart else {"ok": True, "terminated": 0, "skipped": True}
    )
    args_literal = ",".join(_ps_quote(a) for a in args)
    window_style = "Normal" if visible else "Minimized"
    ps = f"Start-Process -FilePath {_ps_quote(chrome_win)} -ArgumentList {args_literal} -WindowStyle {window_style}"
    proc = _pwsh(ps, timeout=20)
    if not proc.get("ok") or proc.get("returncode", 0) not in (0, None):
        return {
            "ok": False,
            "error": "failed to start Windows Chrome via win-tool pwsh",
            "details": proc,
            "chrome_binary": chrome_win,
            "profile": profile_win,
            "extension": extension,
            "terminated": terminated,
        }
    info = cdp.wait_version(port, timeout=12)
    return {
        "ok": bool(info),
        "chrome_binary": chrome_win,
        "profile": profile_win,
        "extension": extension,
        "port": port,
        "version": info,
        "launch_args": args,
        "stealth": {"requested": stealth, "engine": "chromium-launch-flags"},
        "terminated": terminated,
    }


def ensure_bridge(
    port: int,
    chrome_port: int = CHROME_PORT,
    *,
    force_restart: bool = False,
    visible: bool = False,
    stealth: bool = False,
) -> dict[str, Any]:
    info = cdp.version(port)
    chrome_info = cdp.version(chrome_port)
    extension = _windows_extension_dir()

    def state_payload(*, launched: Any = None, shim: Any = None, tab: Any = None) -> dict[str, Any]:
        browser_url = f"http://127.0.0.1:{port}"
        ws_endpoint = (info or {}).get("webSocketDebuggerUrl")
        chrome_payload = launched or {"ok": bool(chrome_info), "port": chrome_port, "version": chrome_info}
        chrome_nested = (
            dict(chrome_payload)
            if isinstance(chrome_payload, dict)
            else {"ok": bool(chrome_info), "value": chrome_payload}
        )
        chrome_nested["cdp_http"] = {
            "ok": bool(info),
            "port": port,
            "browser_url": browser_url,
            "ws_endpoint": ws_endpoint,
            "target_port": chrome_port,
        }
        chrome_nested["devtools"] = {
            "ok": bool(chrome_info),
            "port": chrome_port,
            "browser_url": f"http://127.0.0.1:{chrome_port}",
            "ws_endpoint": (chrome_info or {}).get("webSocketDebuggerUrl"),
        }
        state = {
            "ok": bool(info),
            "browser_url": browser_url,
            "ws_endpoint": ws_endpoint,
            "launched": bool(launched),
            "chrome": chrome_nested,
            "extension": extension,
            "stealth": {
                "requested": stealth,
                "active": bool(stealth and ((launched or {}).get("ok") or chrome_info)),
                "engine": "chromium-launch-flags",
            },
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if shim is not None:
            state["cdp_http"] = shim
        if tab is not None and tab.get("ok"):
            state["bootstrap_tab"] = tab
        return state

    if info and not force_restart:
        state = state_payload()
        state["hide"] = (
            {"ok": True, "skipped": True, "reason": "visible requested"}
            if visible
            else hide_managed_chrome_if_needed(chrome_port)
        )
        write_bridge_state(state)
        return state
    launched = None
    if force_restart or not chrome_info:
        launched = launch_chrome(chrome_port, force_restart=force_restart, visible=visible, stealth=stealth)
        if not launched.get("ok"):
            return launched
        chrome_info = cdp.version(chrome_port)
    shim = start_shim(port, chrome_port)
    info = cdp.version(port)
    tabs_now = cdp.tabs(port)
    _prune_startup_tabs(port, tabs_now)
    tab = cdp.new_tab(port, "about:blank") if info and not tabs_now else {"ok": False}
    if tab.get("ok") and tab.get("tab", {}).get("id"):
        add_owned_tabs([tab["tab"]["id"]])
    state = state_payload(launched=launched, shim=shim, tab=tab)
    state["hide"] = (
        {"ok": True, "skipped": True, "reason": "visible requested"}
        if visible
        else hide_managed_chrome_if_needed(chrome_port)
    )
    write_bridge_state(state)
    return state


def _prune_startup_tabs(port: int, tabs_now: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from .target_lifecycle import prune_owned_tabs

    result = prune_owned_tabs(port, max_owned=MAX_OWNED_TABS)
    tabs = tabs_now if tabs_now is not None else cdp.tabs(port)
    blanks = [
        tab
        for tab in tabs
        if tab.get("type") == "page" and str(tab.get("url") or "") in {"about:blank", "chrome://newtab/"}
    ]
    result["unownedBlankCount"] = len(blanks)
    result["closedUnownedBlank"] = []
    return result


def chrome_should_stay_hidden(port: int = CHROME_PORT) -> bool:
    launch = chrome_launch_diagnostics(port)
    return bool(launch.get("ok") and not launch.get("visibleMode"))


def hide_managed_chrome_if_needed(port: int = CHROME_PORT) -> dict[str, Any]:
    if not chrome_should_stay_hidden(port):
        return {"ok": True, "skipped": True, "reason": "visible mode or chrome unavailable"}
    return set_chrome_visible(port, visible=False)


def set_chrome_visible(port: int = CHROME_PORT, *, visible: bool) -> dict[str, Any]:
    sw = 9 if visible else 0
    x, y, w, h = ("0", "0", "1920", "1080") if visible else ("-32000", "-32000", "1920", "1080")
    visible_literal = "$true" if visible else "$false"
    ok_expr = (
        "$vis -and $r.Left -ge -50 -and $r.Top -ge -50"
        if visible
        else "(-not $vis) -or ($r.Left -le -30000 -and $r.Top -le -30000)"
    )
    ps = f"""
$src=@'
using System;
using System.Runtime.InteropServices;
public static class W {{
  [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd,int nCmdShow);
  [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr hWnd,int X,int Y,int nWidth,int nHeight,bool bRepaint);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
  public struct RECT {{ public int Left; public int Top; public int Right; public int Bottom; }}
}}
'@
Add-Type -TypeDefinition $src -ErrorAction SilentlyContinue
$p=Get-CimInstance Win32_Process | Where-Object {{$_.Name -eq 'chrome.exe' -and $_.CommandLine -like '*remote-debugging-port={port}*' -and $_.CommandLine -like '*chrome-for-testing*'}} | Select-Object -First 1
if($null -eq $p){{[Console]::Out.Write('{{"ok":false,"error":"managed Chrome process not found"}}'); exit 0}}
$proc=Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
if($null -eq $proc){{[Console]::Out.Write('{{"ok":false,"error":"managed Chrome process vanished"}}'); exit 0}}
$hwnd = $proc.MainWindowHandle
if($hwnd -eq 0) {{
  $script:found=[IntPtr]::Zero
  $cb=[W+EnumProc]{{ param($h,$l) $wpid=0; [W]::GetWindowThreadProcessId($h,[ref]$wpid)|Out-Null; if($wpid -eq [uint32]$p.ProcessId){{ $script:found=$h; return $false }}; return $true }}
  [W]::EnumWindows($cb,[IntPtr]::Zero) | Out-Null
  $hwnd=$script:found
}}
if($hwnd -eq 0 -or $hwnd -eq [IntPtr]::Zero){{[Console]::Out.Write('{{"ok":false,"error":"window handle not found"}}'); exit 0}}
[W]::ShowWindowAsync($hwnd,{sw}) | Out-Null
Start-Sleep -Milliseconds 200
$move = [W]::MoveWindow($hwnd,{x},{y},{w},{h},$true)
if ({visible_literal}) {{
  Start-Sleep -Milliseconds 150
  [W]::SetForegroundWindow($hwnd) | Out-Null
}}
$r = New-Object W+RECT
[W]::GetWindowRect($hwnd,[ref]$r) | Out-Null
$vis = [W]::IsWindowVisible($hwnd)
$ok = {ok_expr}
[Console]::Out.Write((@{{
  ok=$ok;
  pid=$p.ProcessId;
  visible={visible_literal};
  actualVisible=$vis;
  hwnd=('0x{{0:X}}' -f $hwnd.ToInt64());
  move=$move;
  rect=@{{
    left=$r.Left;
    top=$r.Top;
    right=$r.Right;
    bottom=$r.Bottom;
    width=($r.Right-$r.Left);
    height=($r.Bottom-$r.Top);
  }}
}} | ConvertTo-Json -Compress))
"""
    transport = _pwsh(ps, timeout=15)
    stdout = str(transport.get("stdout") or "").strip()
    try:
        window = json.loads(stdout) if stdout else {}
    except Exception:
        window = {"ok": False, "error": "visibility command returned non-json", "stdout": stdout[:500]}
    ok = bool(transport.get("ok")) and bool(window.get("ok"))
    return {
        "ok": ok,
        "visible": window.get("visible"),
        "pid": window.get("pid"),
        "window": window,
        "transport": transport,
        "error": None
        if ok
        else (
            window.get("error")
            or transport.get("error")
            or transport.get("stderr")
            or "chrome visibility change failed"
        ),
    }
