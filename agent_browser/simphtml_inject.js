// Derived from GenericAgent (MIT License)
// Copyright (c) 2025 lsdefine
// Adapted for agent-browser-cli CDP integration
//
// Exposes window.__ab_simphtml(opts) returning a JSON string:
//   { ok, url, title, refs: [...], html, counts }
// Element numbers follow the DOM node within this document. Only the latest
// observation is actionable. Never substitute a different node at the same CSS.

(function () {
  if (window.__ab_simphtml && window.__ab_simphtml.__v === 6) return;

  const documentId = crypto.getRandomValues(new Uint32Array(4)).join('-');
  const ids = new WeakMap();
  let nextId = 0, revision = 0;
  let current = new Map(), root = null, snapshotId = '';

  function identity(e) {
    return JSON.stringify([e.id, e.getAttribute('name'), e.getAttribute('type'),
      e.getAttribute('href'), e.getAttribute('role'), e.getAttribute('aria-label'),
      e.getAttribute('placeholder'), e.getAttribute('title'), e.getAttribute('formaction'),
      e.matches('input[type=submit],input[type=button]') ? e.value : '',
      e.matches('button,a,[role=button],[role=link]') ? e.innerText : '']);
  }

  function resolve({ref, token}) {
    if (token !== snapshotId || !root) return null;
    const saved = current.get(ref), node = saved && saved.node.deref();
    return node && node.isConnected && node.ownerDocument === document && root.contains(node)
      && identity(node) === saved.key ? node : null;
  }

  // Read-only views do not replace the latest interactive snapshot.
  function readView(scope, view, limit) {
    const el = scope === document ? document.body : scope;
    if (view === 'html') return {html:el.outerHTML};
    if (!el.getClientRects().length || getComputedStyle(el).visibility !== 'visible')
      return {text:'',truncated:false};
    const text = el.innerText || '';
    // Limit by Unicode code points. Do not split a surrogate pair.
    let chars = 0, end = 0;
    for (const ch of text) {
      if (chars === limit) break;
      end += ch.length;
      chars++;
    }
    return {text:text.slice(0,end), truncated:end < text.length};
  }

  const INTERACTIVE_SEL = 'a[href],button,input,textarea,select,[role=button],[role=link],[role=menuitem],[role=tab],[role=checkbox],[role=radio],[role=textbox],[contenteditable]:not([contenteditable=false]),[onclick],[tabindex]';

  function isVisibleEl(e) {
    const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity) > 0 && r.width > 0 && r.height > 0;
  }

  function cssSelectorFor(e) {
    // Stable-ish path: prefer #id; else build a short tag.class:nth-of-type chain
    // up to <body> for diagnostic output.
    if (e.id && /^[A-Za-z][\w-]*$/.test(e.id) && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) {
      return '#' + CSS.escape(e.id);
    }
    const parts = [];
    let node = e;
    while (node && node.nodeType === 1 && node.tagName !== 'BODY' && node.tagName !== 'HTML') {
      let part = node.tagName.toLowerCase();
      const cls = String(node.className || '').split(/\s+/).filter(c => c && /^[A-Za-z][\w-]*$/.test(c)).slice(0, 2);
      if (cls.length) part += '.' + cls.map(c => CSS.escape(c)).join('.');
      const parent = node.parentElement;
      if (parent) {
        const sameType = Array.from(parent.children).filter(c => c.tagName === node.tagName);
        if (sameType.length > 1) part += ':nth-of-type(' + (sameType.indexOf(node) + 1) + ')';
      }
      parts.unshift(part);
      if (node.id && /^[A-Za-z][\w-]*$/.test(node.id)) { parts[0] = '#' + CSS.escape(node.id) + (parts[0].includes('.') ? parts[0].slice(parts[0].indexOf('.')) : ''); break; }
      node = parent;
    }
    const sel = parts.join(' > ');
    // Report a CSS path only when it addresses exactly this element.
    try {
      if (sel && document.querySelectorAll(sel).length === 1 && document.querySelector(sel) === e) return sel;
    } catch (err) { /* invalid selector */ }
    return '';
  }

  function isOccluded(e, r) {
    // Element is occluded if the topmost element at its center is neither it
    // nor a descendant (something is painted over it).
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) return false; // offscreen, not occluded
    let topEl;
    try { topEl = document.elementFromPoint(cx, cy); } catch (err) { return false; }
    if (!topEl) return false;
    return !(e === topEl || e.contains(topEl) || topEl.contains(e));
  }

  function collectRefs(scope, limit) {
    const nodes = [];
    if (scope !== document && scope.matches(INTERACTIVE_SEL) && isVisibleEl(scope)) nodes.push(scope);
    for (const el of scope.querySelectorAll(INTERACTIVE_SEL)) {
      if (isVisibleEl(el)) nodes.push(el);
      if (nodes.length > limit) break;
    }
    const active = new Map();
    const refs = nodes.slice(0, limit).map(e => {
      if (!ids.has(e)) ids.set(e, '@e' + (++nextId));
      const id = ids.get(e);
      active.set(id, {node:new WeakRef(e), key:identity(e)});
      const r = e.getBoundingClientRect();
      const tag = e.tagName.toLowerCase();
      const sensitive = tag === 'input' && ['password', 'hidden'].includes(e.type);
      const ref = {
        ref: id,
        id: e.id || null,
        tag: tag,
        text: (e.innerText || (!sensitive && e.value) || e.getAttribute('aria-label') || e.getAttribute('title') || e.getAttribute('placeholder') || '').trim().replace(/\s+/g, ' ').slice(0, 160),
        href: e.href || null,
        name: e.getAttribute('name') || null,
        type: e.getAttribute('type') || null,
        rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
        currentValue: !sensitive && ('value' in e) ? (e.value != null ? String(e.value).slice(0, 200) : '') : null,
        checked: (e.type === 'checkbox' || e.type === 'radio') ? !!e.checked : null,
        selectedOption: tag === 'select' ? (e.options && e.selectedIndex >= 0 ? (e.options[e.selectedIndex].textContent || '').trim().slice(0, 120) : '') : null,
        occluded: isOccluded(e, r),
        disabled: e.matches(':disabled') || !!e.closest('[aria-disabled="true"],[inert]') || null,
        cssSelector: cssSelectorFor(e)
      };
      return ref;
    });
    root = scope;
    current = active;
    snapshotId = documentId + '/' + (++revision);
    return {refs, truncated: nodes.length > limit};
  }

  function run(opts) {
    opts = opts || {};
    if (!document.body) return JSON.stringify({ ok: false, error: 'no_body', refs: [], html: '', url: location.href, title: document.title });
    let scope = document;
    if (opts.selector) {
      let found;
      try { found = document.querySelectorAll(opts.selector); }
      catch { return JSON.stringify({ok:false, error:'invalid_selector'}); }
      if (found.length !== 1) return JSON.stringify({ok:false, matches:found.length,
        error:found.length ? 'selector_ambiguous' : 'selector_not_found'});
      scope = found[0];
    }
    const meta = {ok:true, url:location.href, title:document.title, readyState:document.readyState};
    if (opts.view || opts.text_only)
      return JSON.stringify({...meta, ...readView(scope, opts.view || 'text', opts.limit)});
    try {
      const refs = collectRefs(scope, opts.limit || 200);
      const html = opts.refs_only ? '' : (scope === document ? document.body : scope).outerHTML;
      return JSON.stringify({...meta, ...refs, documentId, snapshotId, html});
    } catch {
      return JSON.stringify({ok:false, error:'refs_collection_failed'});
    }
  }

  window.__ab_simphtml = run;
  run.resolve = resolve;
  run.__v = 6;
})();
