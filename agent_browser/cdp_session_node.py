from __future__ import annotations

CDP_SESSION_NODE = r"""
const http = require('http');
let WebSocketCtor = globalThis.WebSocket;
if (!WebSocketCtor) {
  try { WebSocketCtor = require('ws'); }
  catch (_) { WebSocketCtor = require('undici').WebSocket; }
}
const OPEN_STATE = 1;
const listenPort = Number(process.env.AGENT_BROWSER_CDP_SESSION_PORT || 19223);
const targetPort = Number(process.env.AGENT_BROWSER_CDP_TARGET_PORT || 19222);
const sessions = new Map();
let seq = 0;

function json(res, code, payload) {
  res.writeHead(code, {'content-type':'application/json'});
  res.end(JSON.stringify(payload));
}
function readBody(req) {
  return new Promise(resolve => {
    const chunks = [];
    req.on('data', c => chunks.push(c));
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString('utf8');
      if (!raw) return resolve({});
      try { resolve(JSON.parse(raw)); } catch (e) { resolve({__parseError:String(e), raw}); }
    });
  });
}
function onWs(ws, name, handler) {
  if (typeof ws.on === 'function') ws.on(name, handler);
  else ws.addEventListener(name, ev => handler(ev && ev.data !== undefined ? ev.data : ev));
}
function getJson(path) {
  return new Promise((resolve, reject) => {
    const req = http.get({hostname:'127.0.0.1', port:targetPort, path, timeout:4000}, res => {
      const chunks = [];
      res.on('data', c => chunks.push(c));
      res.on('end', () => {
        try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8'))); }
        catch (e) { reject(e); }
      });
    });
    req.on('error', reject);
    req.on('timeout', () => { req.destroy(new Error('timeout')); });
  });
}
async function listTargets() {
  const data = await getJson('/json/list');
  return Array.isArray(data) ? data : [];
}
async function findTarget(targetId) {
  const targets = await listTargets();
  if (targetId) return targets.find(t => String(t.id || '') === String(targetId));
  return targets.find(t => t.type === 'page' && !String(t.url || '').startsWith('devtools://'));
}
function urlFromParams(method, params) {
  params = params || {};
  if (method === 'Network.requestWillBeSent') return ((params.request || {}).url || '');
  if (method === 'Network.responseReceived') return ((params.response || {}).url || '');
  if (method === 'Fetch.requestPaused') return ((params.request || {}).url || '');
  return '';
}
function requestIdFromParams(params) {
  params = params || {};
  return String(params.requestId || params.loaderId || '');
}
function shouldKeep(sess, method, params) {
  const filter = String(sess.filter || '').trim();
  if (!filter) return true;
  const url = urlFromParams(method, params);
  const requestId = requestIdFromParams(params);
  // Support simple OR tokens: "aipaycards|wallet|/api/" (substring each).
  // Previously treated the whole string as one literal includes(), so pipe filters matched nothing.
  const tokens = filter.split('|').map((t) => t.trim()).filter(Boolean);
  if (url) {
    const matched = tokens.length === 0 ? true : tokens.some((t) => url.includes(t));
    if (matched && requestId) sess.matchedRequestIds.add(requestId);
    return matched;
  }
  if (requestId && sess.matchedRequestIds.has(requestId)) return true;
  return false;
}
function record(sess, msg) {
  if (!msg || !msg.method) return;
  if (!shouldKeep(sess, msg.method, msg.params || {})) return;
  sess.events.push({seq: ++seq, ts: Date.now() / 1000, targetId: sess.targetId, method: msg.method, params: msg.params || {}});
  if (sess.events.length > 5000) sess.events.splice(0, sess.events.length - 5000);
  if (msg.method === 'Fetch.requestPaused') {
    const rid = (msg.params || {}).requestId;
    if (rid) {
      sess.pending.set(rid, {targetId:sess.targetId, requestId:rid, ts:Date.now()/1000, params:msg.params || {}});
    setTimeout(() => {
        if (!sess.pending.has(rid)) return;
        sendCdp(sess, 'Fetch.continueRequest', {requestId:rid}).catch(() => {});
        sess.pending.delete(rid);
      }, 30000);
    }
  }
}
function sendCdp(sess, method, params) {
  return new Promise((resolve, reject) => {
    if (!sess.ws || sess.ws.readyState !== OPEN_STATE) return reject(new Error('session_not_open'));
    const id = ++sess.nextId;
    const timer = setTimeout(() => {
      sess.pendingCalls.delete(id);
      reject(new Error('cdp_timeout'));
    }, 15000);
    sess.pendingCalls.set(id, {resolve, reject, timer});
    sess.ws.send(JSON.stringify({id, method, params: params || {}}));
  });
}
async function attach(body) {
  const target = await findTarget(body.targetId || '');
  if (!target || !target.webSocketDebuggerUrl) return {ok:false, error:'target_not_found', targetId:body.targetId || ''};
  const targetId = String(target.id || '');
  if (sessions.has(targetId) && sessions.get(targetId).ws.readyState === OPEN_STATE) {
    const sess = sessions.get(targetId);
    sess.filter = body.filter || sess.filter || '';
    return {ok:true, reused:true, targetId, url:target.url || '', eventCount:sess.events.length};
  }
  const sess = {targetId, target, filter: body.filter || '', matchedRequestIds:new Set(), nextId:0, events:[], pending:new Map(), pendingCalls:new Map(), createdAt:Date.now()/1000};
  sessions.set(targetId, sess);
  await new Promise((resolve, reject) => {
    const ws = new WebSocketCtor(target.webSocketDebuggerUrl);
    sess.ws = ws;
    const timer = setTimeout(() => reject(new Error('ws_open_timeout')), 8000);
    onWs(ws, 'open', () => { clearTimeout(timer); resolve(); });
    onWs(ws, 'message', data => {
      let msg;
      try { msg = JSON.parse(String(data)); } catch (_) { return; }
      if (msg.id && sess.pendingCalls.has(msg.id)) {
        const call = sess.pendingCalls.get(msg.id);
        sess.pendingCalls.delete(msg.id);
        clearTimeout(call.timer);
        if (msg.error) call.reject(msg.error);
        else call.resolve(msg.result || {});
        return;
      }
      record(sess, msg);
    });
    onWs(ws, 'close', () => { sess.closedAt = Date.now()/1000; });
    onWs(ws, 'error', e => { sess.lastError = String(e && (e.message || e.error || e)); });
  });
  const domains = Array.isArray(body.domains) && body.domains.length ? body.domains : ['Network'];
  for (const domain of domains) {
    const method = String(domain).includes('.') ? String(domain) : `${domain}.enable`;
    try { await sendCdp(sess, method, {}); } catch (e) { sess.lastError = String(e); }
  }
  return {ok:true, targetId, url:target.url || '', domains, filter:sess.filter};
}
async function detach(body) {
  const targetId = String(body.targetId || '');
  const sess = sessions.get(targetId);
  if (!sess) return {ok:true, detached:false, reason:'not_attached', targetId};
  try { if (sess.ws) sess.ws.close(); } catch (_) {}
  sessions.delete(targetId);
  return {ok:true, detached:true, targetId};
}
function status() {
  const rows = [];
  for (const [targetId, sess] of sessions.entries()) {
    rows.push({targetId, url:(sess.target || {}).url || '', open:!!sess.ws && sess.ws.readyState === OPEN_STATE, eventCount:sess.events.length, pendingCount:sess.pending.size, filter:sess.filter || ''});
  }
  return {ok:true, port:listenPort, targetPort, pid:process.pid, sessionCount:rows.length, sessions:rows};
}
function events(query) {
  const targetId = query.searchParams.get('targetId') || '';
  const since = Number(query.searchParams.get('since') || 0);
  const domain = query.searchParams.get('domain') || '';
  const limit = Math.max(1, Math.min(Number(query.searchParams.get('limit') || 200), 2000));
  let out = [];
  for (const sess of sessions.values()) {
    if (targetId && sess.targetId !== targetId) continue;
    out.push(...sess.events.filter(e => e.seq > since));
  }
  if (domain) out = out.filter(e => String(e.method || '').startsWith(domain + '.'));
  out.sort((a,b) => a.seq - b.seq);
  return {ok:true, count:out.slice(-limit).length, events:out.slice(-limit), lastSeq: out.length ? out[out.length - 1].seq : since};
}
async function command(body) {
  const targetId = String(body.targetId || '');
  const sess = sessions.get(targetId);
  if (!sess) return {ok:false, error:'session_not_attached', targetId};
  try {
    const result = await sendCdp(sess, String(body.method || ''), body.params || {});
    return {ok:true, targetId, method:body.method, result};
  } catch (e) {
    return {ok:false, targetId, method:body.method, error:String(e && (e.message || e))};
  }
}
async function intercept(body) {
  const targetId = String(body.targetId || '');
  const sess = sessions.get(targetId);
  if (!sess) return {ok:false, error:'session_not_attached', targetId};
  if (!body.enabled) {
    await sendCdp(sess, 'Fetch.disable', {}).catch(() => {});
    return {ok:true, targetId, enabled:false};
  }
  const patterns = Array.isArray(body.patterns) && body.patterns.length ? body.patterns : [{urlPattern:'*', requestStage:'Request'}];
  const result = await sendCdp(sess, 'Fetch.enable', {patterns});
  return {ok:true, targetId, enabled:true, patterns, result};
}
function pending(query) {
  const targetId = query.searchParams.get('targetId') || '';
  const out = [];
  for (const sess of sessions.values()) {
    if (targetId && sess.targetId !== targetId) continue;
    out.push(...Array.from(sess.pending.values()));
  }
  return {ok:true, count:out.length, pending:out};
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://127.0.0.1:${listenPort}`);
    if (req.method === 'GET' && url.pathname === '/status') return json(res, 200, status());
    if (req.method === 'GET' && url.pathname === '/events') return json(res, 200, events(url));
    if (req.method === 'GET' && url.pathname === '/pending') return json(res, 200, pending(url));
    if (req.method === 'POST' && url.pathname === '/attach') return json(res, 200, await attach(await readBody(req)));
    if (req.method === 'POST' && url.pathname === '/detach') return json(res, 200, await detach(await readBody(req)));
    if (req.method === 'POST' && url.pathname === '/command') return json(res, 200, await command(await readBody(req)));
    if (req.method === 'POST' && url.pathname === '/intercept') return json(res, 200, await intercept(await readBody(req)));
    return json(res, 404, {ok:false, error:'not_found', path:url.pathname});
  } catch (e) {
    return json(res, 500, {ok:false, error:String(e && (e.message || e))});
  }
});
server.listen(listenPort, '127.0.0.1');
"""
