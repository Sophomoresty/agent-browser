from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

from .config import STATE_DIR
from .node_runtime import node_env

LIVE_SCRIPT = STATE_DIR / "live-bridge.cjs"

NODE_LIVE_BRIDGE = r"""
const http = require('http');
const WebSocket = require('ws');
const { execFileSync } = require('child_process');
const listenPort = Number(process.env.AGENT_BROWSER_LIVE_PORT || 28765);
const state = { sessions: {}, results: {}, acks: {}, latest: null };

function peerCommand(port) {
  if (!port) return '';
  try {
    const out = execFileSync('/usr/sbin/lsof', ['-nP', '-iTCP:' + port, '-sTCP:ESTABLISHED', '-Fp'], { encoding: 'utf8', timeout: 2000 });
    const pids = [];
    for (const line of out.split(/\n/)) {
      if (line.startsWith('p')) pids.push(line.slice(1).trim());
    }
    for (const pid of pids) {
      if (!pid || pid === String(process.pid)) continue;
      const cmd = execFileSync('/bin/ps', ['-p', pid, '-o', 'command='], { encoding: 'utf8', timeout: 2000 }).trim();
      if (cmd) return cmd;
    }
  } catch (_) {}
  return '';
}

// Official Google Chrome.app is the user's main browser. AB Test Chrome.app
// stays on the extension's own label (managed / instance name). An unpacked
// copy of the managed extension inside main Chrome still announces "managed";
// retag those sockets to son so --label son reaches the main browser.
function hostLabel(cmd) {
  if (!cmd || cmd.includes('AB Test Chrome.app')) return '';
  if (cmd.includes('/Applications/Google Chrome.app')) return 'son';
  return '';
}

function sendJson(res, payload) {
  res.writeHead(200, {'content-type':'application/json'});
  res.end(JSON.stringify(payload));
}

function activeSessions() {
  return Object.values(state.sessions)
    .filter(s => s.ws && s.ws.readyState === WebSocket.OPEN)
    .map(s => ({id:s.id, url:s.url || '', title:s.title || '', type:'ext_ws', label:s.label || 'managed', connected_at:s.connected_at}));
}

const server = http.createServer((req, res) => {
  if (req.method === 'GET') return sendJson(res, {ok:true, sessions: activeSessions().length});
  let body = '';
  req.on('data', c => body += c);
  req.on('end', () => {
    let data = {};
    try { data = body ? JSON.parse(body) : {}; } catch (_) {}
    if (req.url === '/link') {
      if (data.cmd === 'get_all_sessions') return sendJson(res, {r: activeSessions()});
      if (data.cmd === 'find_session') {
        const p = String(data.url_pattern || '');
        return sendJson(res, {r: activeSessions().filter(s => !p || s.url.includes(p)).map(s => [s.id, s])});
      }
      if (data.cmd === 'execute_js') {
        return runCommand(data.sessionId, data.code, Number(data.timeout || 10))
          .then(r => sendJson(res, {r}))
          .catch(e => sendJson(res, {r:{error:String(e && e.message || e)}}));
      }
    }
    sendJson(res, {ok:false, error:'unknown command'});
  });
});

const wss = new WebSocket.Server({server});
wss.on('connection', (ws, req) => {
  ws._label = 'managed';
  ws._hostLabel = hostLabel(peerCommand(req.socket && req.socket.remotePort));
  if (ws._hostLabel) ws._label = ws._hostLabel;
  ws.on('message', raw => {
    let data;
    try { data = JSON.parse(String(raw)); } catch (_) { return; }
    if (data.type === 'ext_ready' || data.type === 'tabs_update') {
      if (data.label && !ws._hostLabel) ws._label = data.label;
      if (ws._hostLabel) ws._label = ws._hostLabel;
      for (const tab of (data.tabs || [])) registerTab(ws, tab);
    } else if (data.type === 'ack') {
      state.acks[data.id || ''] = true;
    } else if (data.type === 'result') {
      state.results[data.id] = {success:true, data:data.result, newTabs:data.newTabs || []};
    } else if (data.type === 'error') {
      state.results[data.id] = {success:false, data:data.error, newTabs:data.newTabs || []};
    }
  });
  ws.on('close', () => {
    for (const [id, s] of Object.entries(state.sessions)) if (s.ws === ws) delete state.sessions[id];
  });
});

function registerTab(ws, tab) {
  const id = String(tab.id);
  state.sessions[id] = {id, ws, url:tab.url || '', title:tab.title || '', label:ws._label || 'managed', connected_at:Date.now()/1000};
  state.latest = id;
}

function runCommand(sessionId, code, timeoutSec) {
  return new Promise((resolve, reject) => {
    const sessions = activeSessions();
    const sid = sessionId ? String(sessionId) : (state.latest || (sessions[0] && sessions[0].id));
    const sess = state.sessions[sid];
    if (!sess || !sess.ws || sess.ws.readyState !== WebSocket.OPEN) return reject(new Error('live_session_not_found'));
    const id = `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    sess.ws.send(JSON.stringify({id, code, tabId:Number(sid)}));
    const start = Date.now();
    const timer = setInterval(() => {
      if (state.results[id]) {
        clearInterval(timer);
        const r = state.results[id]; delete state.results[id]; delete state.acks[id];
        if (r.success) resolve({data:r.data, newTabs:r.newTabs}); else reject(new Error(typeof r.data === 'string' ? r.data : JSON.stringify(r.data)));
      } else if (Date.now() - start > timeoutSec * 1000) {
        clearInterval(timer);
        reject(new Error(state.acks[id] ? 'live_result_timeout_after_ack' : 'live_delivery_timeout'));
      }
    }, 100);
  });
}

server.listen(listenPort, '127.0.0.1');
"""


def live_status(port: int) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as resp:
            text = resp.read(80).decode("utf-8", "replace")
            return {"ok": True, "port": port, "status": resp.status, "text": text}
    except urllib.error.HTTPError as exc:
        text = exc.read(80).decode("utf-8", "replace")
        return {"ok": True, "port": port, "status": exc.code, "text": text}
    except Exception as exc:
        return {"ok": False, "port": port, "error": str(exc)}


def live_link_status(port: int) -> dict[str, Any]:
    try:
        sessions = live_sessions(port)
        return {
            "ok": bool(sessions.get("ok")),
            "port": sessions.get("port"),
            "session_count": len(sessions.get("sessions", [])),
        }
    except Exception:
        return {"ok": False, "port": port}


def start_live_bridge(port: int) -> dict[str, Any]:
    status = live_status(port)
    if status.get("ok"):
        return {"ok": True, "already_running": True, "port": port, "status": status}
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LIVE_SCRIPT.write_text(NODE_LIVE_BRIDGE, encoding="utf-8")
    proc = subprocess.Popen(
        ["node", str(LIVE_SCRIPT)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=node_env({"AGENT_BROWSER_LIVE_PORT": str(port)}),
        start_new_session=True,
    )
    for _ in range(20):
        status = live_status(port)
        if status.get("ok"):
            return {"ok": True, "pid": proc.pid, "port": port, "status": status}
        time.sleep(0.2)
    return {"ok": False, "pid": proc.pid, "port": port, "error": "live bridge did not become ready"}


def live_sessions(port: int) -> dict[str, Any]:
    return _link_command(port, {"cmd": "get_all_sessions"}, timeout=5)


def _link_command(port: int, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    ports = [port]
    script = f"""
const ports = {json.dumps(ports)};
const payload = {json.dumps(payload, ensure_ascii=False)};
(async () => {{
  let last = null;
  for (const p of ports) {{
    try {{
      const r = await fetch(`http://127.0.0.1:${{p}}/link`, {{method:'POST', headers:{{'content-type':'application/json'}}, body:JSON.stringify(payload)}});
      const text = await r.text();
      const data = JSON.parse(text);
      console.log(JSON.stringify({{ok:true, port:p, data}}));
      return;
    }} catch (e) {{ last = String(e); }}
  }}
  console.log(JSON.stringify({{ok:false, error:last || 'link unavailable'}}));
  process.exit(1);
}})();
"""
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout + 3,
        env=node_env(),
    )
    if proc.returncode != 0:
        return {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}
    data = json.loads(proc.stdout.strip())
    inner = data.get("data", {})
    return {
        "ok": bool(data.get("ok")) and "error" not in inner,
        "port": data.get("port"),
        "sessions": inner.get("r", []),
        "raw": inner,
    }


def live_execute(
    port: int, structured_command: dict[str, Any], *, session_id: str | None = None, timeout: float = 10.0
) -> dict[str, Any]:
    payload = {"cmd": "execute_js", "sessionId": session_id, "code": structured_command, "timeout": timeout}
    data = _link_command(port, payload, timeout=timeout)
    if not data.get("ok"):
        return data
    result = data.get("raw", {}).get("r", data.get("raw", {}))
    return {"ok": not (isinstance(result, dict) and result.get("error")), "result": result}
