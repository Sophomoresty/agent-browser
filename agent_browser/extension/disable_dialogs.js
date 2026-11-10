// Castle HEV fingerprints MAIN-world Proxy(Document.visibilityState/hasFocus)
// and replaced window.alert. Leave natives alone on x.ai / grok / castle.
function isCastleSignupHost() {
  try {
    const h = String(location.hostname || "");
    return (
      h === "accounts.x.ai" ||
      h === "grok.com" ||
      h.endsWith(".grok.com") ||
      h === "cdn.castle.io" ||
      h.endsWith(".castle.io")
    );
  } catch (e) {
    return false;
  }
}
if (isCastleSignupHost()) {
  // no-op
} else {

// Force visibilityState=visible. Chrome launched offscreen (-32000) never
// transitions to visible even after window move; sites with auth refresh
// loops (Supabase) freeze without this.
// Override on Document.prototype so toString() shows [native code].
(function() {
  const proto = Document.prototype;
  const origVis = Object.getOwnPropertyDescriptor(proto, 'visibilityState');
  const origHid = Object.getOwnPropertyDescriptor(proto, 'hidden');
  if (origVis && origVis.get) {
    const nativeVis = origVis.get;
    Object.defineProperty(proto, 'visibilityState', {
      get: new Proxy(nativeVis, { apply() { return 'visible'; } }),
      configurable: true, enumerable: true
    });
  }
  if (origHid && origHid.get) {
    const nativeHid = origHid.get;
    Object.defineProperty(proto, 'hidden', {
      get: new Proxy(nativeHid, { apply() { return false; } }),
      configurable: true, enumerable: true
    });
  }
})();

// Override hasFocus to return true. Without this, Turnstile generates invalid tokens
// because it detects hasFocus=false + visible=true as inconsistent (bot signal).
(function() {
  Document.prototype.hasFocus = new Proxy(Document.prototype.hasFocus, {
    apply() { return true; }
  });
})();

// Clear expired Supabase auth tokens from cookies at document_start.
// Stale tokens cause infinite refresh_token loops that block login.
// Only clear if token is actually expired; valid tokens are left alone.
(function() {
  try {
    if (!location.hostname.includes('aipaycards')) return;
    var cookies = document.cookie.split(';');
    var authCookie = cookies.find(function(c) { return c.trim().startsWith('sb-sub-auth-token='); });
    if (!authCookie) return;
    var val = decodeURIComponent(authCookie.split('=').slice(1).join('='));
    var parsed = JSON.parse(val);
    if (!parsed.access_token) return;
    var payload = JSON.parse(atob(parsed.access_token.split('.')[1]));
    if (Date.now() / 1000 > payload.exp) {
      // Token expired — nuke all auth cookies to prevent refresh loop
      cookies.forEach(function(c) {
        var name = c.split('=')[0].trim();
        if (name.startsWith('sb-') || name.includes('auth')) {
          document.cookie = name + '=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/';
          document.cookie = name + '=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/;domain=.aipaycards.com';
        }
      });
      // Also clear localStorage
      Object.keys(localStorage).filter(function(k) {
        return k.includes('supabase') || k.includes('sb-') || k.includes('auth-token');
      }).forEach(function(k) { localStorage.removeItem(k); });
    }
  } catch(e) {}
})();

// Disable alert/confirm/prompt to prevent page JS from blocking extension
(function() {
  const _log = console.log.bind(console);
  function toast(type, msg) {
    _log('[AgentBrowser] ' + type + ' suppressed:', msg);
    try {
      // Do not inject UI into Cloudflare challenge pages.
      const t = String(document.title || '');
      const u = String(location.href || '');
      if (/Just a moment|请稍候|請稍候/i.test(t) || u.includes('__cf_chl') || location.hostname.includes('challenges.cloudflare.com')) {
        return;
      }
      const d = document.createElement('div');
      d.textContent = '[' + type + '] ' + msg;
      Object.assign(d.style, {
        position:'fixed', top:'12px', right:'12px', zIndex:'2147483647',
        background:'#222', color:'#fff', padding:'10px 18px', borderRadius:'8px',
        fontSize:'14px', maxWidth:'420px', wordBreak:'break-all',
        boxShadow:'0 4px 16px rgba(0,0,0,.3)', opacity:'1',
        transition:'opacity .5s', pointerEvents:'none'
      });
      (document.body || document.documentElement).appendChild(d);
      setTimeout(() => { d.style.opacity = '0'; }, 3000);
      setTimeout(() => { d.remove(); }, 3600);
    } catch(e) {}
  }
  window.alert = function(msg) { toast('alert', msg); };
  window.confirm = function(msg) { toast('confirm', msg); return true; };
  window.prompt = function(msg, def) { toast('prompt', msg); return def || null; };
})();

}
