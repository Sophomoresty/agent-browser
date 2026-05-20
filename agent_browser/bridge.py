from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import cdp
from .config import CDP_HTTP_PID_FILE, CDP_HTTP_SCRIPT, CHROME_BINARY_ROOT, CHROME_PORT, CHROME_PROFILE, EXTENSION_DIR, STATE_DIR
from .state import write_bridge_state

NODE_SHIM = r'''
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
'''


def find_chrome_binary() -> Path | None:
    env = os.environ.get("AGENT_BROWSER_CHROME_BINARY")
    if env and Path(env).exists():
        return Path(env)
    candidates = sorted(CHROME_BINARY_ROOT.glob("*/chrome-win64/chrome.exe"), reverse=True)
    return candidates[0] if candidates else None


def _wsl_to_windows_path(path: Path | str) -> str | None:
    s = str(path)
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


def _windows_extension_dir() -> dict[str, Any]:
    env = os.environ.get("AGENT_BROWSER_EXTENSION_WINDOWS_DIR")
    if env:
        wsl = windows_to_wsl_path(env)
        exists = bool(wsl and wsl.is_dir() and (wsl / "manifest.json").exists())
        return {"ok": exists, "windows_path": env, "wsl_path": str(wsl) if wsl else None, "source": "env", "manifest": str(wsl / "manifest.json") if wsl else None, "error": None if exists else "extension manifest missing"}
    metadata = EXTENSION_DIR / ".managed-bridge.json"
    if metadata.exists():
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
            win_path = data.get("windows_managed_dir")
            wsl_path = data.get("windows_managed_dir_wsl")
            if win_path and wsl_path and Path(wsl_path).is_dir() and (Path(wsl_path) / "manifest.json").exists():
                sync = _sync_extension_dir(Path(wsl_path))
                return {"ok": True, "windows_path": win_path, "wsl_path": wsl_path, "source": "metadata", "synced": sync}
        except Exception:
            pass
    converted = _wsl_to_windows_path(EXTENSION_DIR)
    if converted and EXTENSION_DIR.is_dir() and (EXTENSION_DIR / "manifest.json").exists():
        return {"ok": True, "windows_path": converted, "wsl_path": str(EXTENSION_DIR), "source": "converted"}
    mirror = CHROME_BINARY_ROOT.parent / "managed-extension"
    if EXTENSION_DIR.is_dir():
        try:
            mirror.mkdir(parents=True, exist_ok=True)
            for item in EXTENSION_DIR.iterdir():
                if item.name == ".managed-bridge.json":
                    continue
                dest = mirror / item.name
                if item.is_file():
                    shutil.copy2(item, dest)
            converted_mirror = _wsl_to_windows_path(mirror)
            if converted_mirror:
                return {"ok": True, "windows_path": converted_mirror, "wsl_path": str(mirror), "source": "copied_mirror"}
        except Exception as exc:
            return {"ok": False, "error": f"extension mirror failed: {exc}", "source": str(EXTENSION_DIR)}
    return {"ok": False, "error": "extension directory not loadable by Windows Chrome", "source": str(EXTENSION_DIR)}


def _sync_extension_dir(destination: Path) -> dict[str, Any]:
    if not EXTENSION_DIR.is_dir():
        return {"ok": False, "error": "source extension missing", "source": str(EXTENSION_DIR)}
    copied = 0
    try:
        destination.mkdir(parents=True, exist_ok=True)
        for item in EXTENSION_DIR.iterdir():
            if not item.is_file():
                continue
            shutil.copy2(item, destination / item.name)
            copied += 1
        return {"ok": True, "copied": copied, "source": str(EXTENSION_DIR), "destination": str(destination)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "source": str(EXTENSION_DIR), "destination": str(destination)}


def _pwsh(command: str, timeout: float = 20.0) -> dict[str, Any]:
    try:
        proc = subprocess.run(["win-tool", "pwsh", "--", "-NoLogo", "-NoProfile", "-Command", command], capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    try:
        wrapper = json.loads(proc.stdout)
    except Exception:
        wrapper = {"ok": proc.returncode == 0, "stdout": proc.stdout, "stderr": proc.stderr, "returncode": proc.returncode}
    return wrapper


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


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
    proc = subprocess.Popen(["node", str(CDP_HTTP_SCRIPT)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    CDP_HTTP_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    info = cdp.wait_version(listen_port, timeout=5)
    return {"ok": bool(info), "pid": proc.pid, "port": listen_port, "target_port": target_port}


def launch_chrome(port: int = CHROME_PORT, *, force_restart: bool = False) -> dict[str, Any]:
    chrome = find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "managed chrome binary not found", "searched": str(CHROME_BINARY_ROOT)}
    chrome_win = _wsl_to_windows_path(chrome)
    profile_win = _wsl_to_windows_path(CHROME_PROFILE)
    if not chrome_win or not profile_win:
        return {"ok": False, "error": "managed Chrome paths must be Windows-loadable /mnt/<drive> paths", "chrome_binary": str(chrome), "profile": str(CHROME_PROFILE)}
    CHROME_PROFILE.mkdir(parents=True, exist_ok=True)
    extension = _windows_extension_dir()
    if not extension.get("ok"):
        return {"ok": False, "error": "managed extension is not Windows-loadable", "chrome_binary": chrome_win, "profile": profile_win, "extension": extension}
    args = [f"--remote-debugging-port={port}", f"--user-data-dir={profile_win}", "--no-first-run", "--no-default-browser-check", "--remote-allow-origins=*"]
    args.append(f"--load-extension={extension['windows_path']}")
    args.append("about:blank")
    terminated = _terminate_stale_managed_chrome(port) if force_restart else {"ok": True, "terminated": 0, "skipped": True}
    args_literal = "@(" + ",".join(_ps_quote(a) for a in args) + ")"
    ps = f"$argsList = {args_literal}; Start-Process -FilePath {_ps_quote(chrome_win)} -ArgumentList $argsList -WindowStyle Minimized"
    proc = _pwsh(ps, timeout=20)
    if not proc.get("ok") or proc.get("returncode", 0) not in (0, None):
        return {"ok": False, "error": "failed to start Windows Chrome via win-tool pwsh", "details": proc, "chrome_binary": chrome_win, "profile": profile_win, "extension": extension, "terminated": terminated}
    info = cdp.wait_version(port, timeout=12)
    return {"ok": bool(info), "chrome_binary": chrome_win, "profile": profile_win, "extension": extension, "port": port, "version": info, "launch_args": args, "terminated": terminated}


def ensure_bridge(port: int, chrome_port: int = CHROME_PORT, *, force_restart: bool = False) -> dict[str, Any]:
    info = cdp.version(port)
    chrome_info = cdp.version(chrome_port)
    if info and not force_restart:
        extension = _windows_extension_dir()
        state = {"ok": True, "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": info.get("webSocketDebuggerUrl"), "launched": False, "chrome": {"ok": bool(chrome_info), "port": chrome_port, "version": chrome_info}, "extension": extension}
        write_bridge_state(state)
        return state
    launched = None
    if force_restart or not chrome_info:
        launched = launch_chrome(chrome_port, force_restart=force_restart)
        if not launched.get("ok"):
            return launched
    shim = start_shim(port, chrome_port)
    info = cdp.version(port)
    state = {"ok": bool(info), "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": (info or {}).get("webSocketDebuggerUrl"), "chrome": launched or {"ok": True, "port": chrome_port}, "cdp_http": shim, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    write_bridge_state(state)
    return state
