from __future__ import annotations

import json
import os
import signal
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


def launch_chrome(port: int = CHROME_PORT) -> dict[str, Any]:
    chrome = find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "managed chrome binary not found", "searched": str(CHROME_BINARY_ROOT)}
    CHROME_PROFILE.mkdir(parents=True, exist_ok=True)
    cmd = [str(chrome), f"--remote-debugging-port={port}", f"--user-data-dir={CHROME_PROFILE}", "--no-first-run", "--no-default-browser-check", "--remote-allow-origins=*"]
    if EXTENSION_DIR.is_dir():
        cmd.append(f"--load-extension={EXTENSION_DIR}")
    cmd.append("about:blank")
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    info = cdp.wait_version(port, timeout=12)
    return {"ok": bool(info), "chrome_binary": str(chrome), "profile": str(CHROME_PROFILE), "port": port, "version": info}


def ensure_bridge(port: int, chrome_port: int = CHROME_PORT) -> dict[str, Any]:
    info = cdp.version(port)
    if info:
        state = {"ok": True, "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": info.get("webSocketDebuggerUrl"), "launched": False}
        write_bridge_state(state)
        return state
    chrome_info = cdp.version(chrome_port)
    launched = None
    if not chrome_info:
        launched = launch_chrome(chrome_port)
        if not launched.get("ok"):
            return launched
    shim = start_shim(port, chrome_port)
    info = cdp.version(port)
    state = {"ok": bool(info), "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": (info or {}).get("webSocketDebuggerUrl"), "chrome": launched or {"ok": True, "port": chrome_port}, "cdp_http": shim, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    write_bridge_state(state)
    return state
