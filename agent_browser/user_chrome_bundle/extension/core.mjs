/** Pure tab routing rules shared by the worker and regression tests. */
export class BridgeError extends Error {
  constructor(code, message) { super(message); this.code = code; }
}
export function webURL(value) {
  let u;
  try { u = new URL(value); } catch { throw new BridgeError('INVALID_URL', '需要完整的 http(s) URL。'); }
  if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password)
    throw new BridgeError('INVALID_URL', '仅支持不含凭据的 http(s) 页面。');
  return u;
}
export const sameURL = (a, b) => { try { return webURL(a).href === webURL(b).href; } catch { return false; } };
export function taskLabel(value) {
  if(value===undefined)return;
  if(typeof value!=='string' || !value.trim() || [...value].length>32 ||
      /[\p{Cc}\u202a-\u202e\u2066-\u2069\ufeff]|:\/\/|\S+@\S+/u.test(value))
    throw new BridgeError('INVALID_ARGUMENT','Use a short, non-sensitive task name (1-32 characters).');
  return value.trim().replace(/\s+/gu,' ');
}
export function selectTab(tabs, {url, sessionId, taskName, reuse = 'related', excludeTabId}, leases) {
  const target = webURL(url);
  if (reuse === 'never') return null;
  return tabs.map(tab => {
    const lease = leases[tab.id];
    if (tab.id === excludeTabId || tab.active || tab.pinned || tab.audible || tab.incognito || (lease && lease.sessionId !== sessionId)) return null;
    if (taskName && lease && lease.taskName!==taskName) return null;
    let u; try { u = webURL(tab.pendingUrl || tab.url); } catch { return null; }
    const exact = u.href === target.href;
    // A user's unrelated document must never be redirected. Related reuse is for owned tabs.
    if (!exact && !(reuse === 'related' && lease?.sessionId === sessionId && u.origin === target.origin)) return null;
    return {tab, score: (exact ? 100 : 10) + (lease?.sessionId === sessionId ? 20 : 0)};
  }).filter(Boolean).sort((a,b) => b.score - a.score || a.tab.id - b.tab.id)[0]?.tab || null;
}
export function cookieIdentity(c) {
  return JSON.stringify([c.name, c.domain, c.path, c.storeId, c.partitionKey?.topLevelSite ?? null,
    c.partitionKey?.hasCrossSiteAncestor ?? null]);
}
export function mergeCookies(...lists) {
  return [...new Map(lists.flat().map(c => [cookieIdentity(c), c])).values()]
    .sort((a,b) => b.path.length - a.path.length || a.name.localeCompare(b.name));
}
export class SerialQueue {
  #tails = new Map();
  run(key, fn) {
    const previous = this.#tails.get(key) || Promise.resolve();
    const next = previous.catch(() => {}).then(fn);
    this.#tails.set(key, next);
    next.finally(() => { if (this.#tails.get(key) === next) this.#tails.delete(key); }).catch(() => {});
    return next;
  }
}
export const tabInfo = t => ({id:t.id, url:t.pendingUrl || t.url, title:t.title || '', active:!!t.active,
  pinned:!!t.pinned, audible:!!t.audible, windowId:t.windowId, groupId:t.groupId, status:t.status, discarded:!!t.discarded});

// Only a freshly recorded creation is disposable. Old leases and reused user tabs
// never acquire ownership merely because their URL or tab number matches.
export function canCloseCreated(lease, tab) {
  return lease?.created === true && !lease.keep && Number.isInteger(lease.createdWindow) &&
    tab?.windowId === lease.createdWindow && !tab.incognito && !tab.active && !tab.pinned &&
    !tab.audible && !tab.pendingUrl && (/^https?:/.test(tab.url || '') || (lease.preparing && tab.url==='about:blank')) &&
    tab.groupId === (lease.agentGroup ?? -1);
}
