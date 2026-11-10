;(function () {
  // NEVER mutate Cloudflare challenge pages — badge/CSP stripping breaks Turnstile.
  function isCfChallenge() {
    try {
      const h = String(location.hostname || "");
      const u = String(location.href || "");
      const t = String(document.title || "");
      if (h.includes("challenges.cloudflare.com")) return true;
      if (u.includes("__cf_chl") || u.includes("cdn-cgi/challenge")) return true;
      if (/Just a moment|请稍候|請稍候/i.test(t)) return true;
      if (window._cf_chl_opt) return true;
      const b = String((document.body && document.body.innerText) || "").slice(0, 400);
      if (
        /正在进行安全验证|正在執行安全驗證|Checking your browser|Verify you are human|确认您是真人|needs to review the security/i.test(
          b
        )
      ) {
        return true;
      }
    } catch (e) {}
    return false;
  }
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
  if (isCfChallenge()) return;
  if (isCastleSignupHost()) return;
  if (/streamlit/i.test(document.title)) return;

  // Remove meta CSP tags (safe pages only)
  document.querySelectorAll('meta[http-equiv="Content-Security-Policy"]').forEach((e) => e.remove());

  // Indicator badge at bottom-right (userscript style)
  (function () {
    if (window.self !== window.top) return;
    if (isCfChallenge()) return;
    const host = document.createElement("div");
    host.id = "agent-browser-ind";
    host.style.cssText =
      "position:fixed;bottom:6px;right:6px;width:8px;height:8px;z-index:99999;pointer-events:none;";
    const shadow = host.attachShadow({ mode: "closed" });
    const d = document.createElement("div");
    d.style.cssText = "width:8px;height:8px;border-radius:50%;background:#22c55e;opacity:0.85;";
    shadow.appendChild(d);
    (document.body || document.documentElement).appendChild(host);
  })();

  const TID = "agent-browser-cmd";
  new MutationObserver((muts) => {
    for (const m of muts)
      for (const n of m.addedNodes) {
        if (n.id === TID || (n.querySelector && n.querySelector("#" + TID))) {
          const el = n.id === TID ? n : n.querySelector("#" + TID);
          handle(el);
        }
      }
  }).observe(document.documentElement, { childList: true, subtree: true });

  async function handle(el) {
    try {
      const req = el.textContent.trim() ? JSON.parse(el.textContent) : { cmd: "cookies" };
      const cmd = req.cmd || "cookies";
      let resp;
      if (cmd === "cookies") {
        resp = await chrome.runtime.sendMessage({ cmd: "cookies", url: req.url || location.href });
      } else if (cmd === "cdp") {
        resp = await chrome.runtime.sendMessage({
          cmd: "cdp",
          method: req.method,
          params: req.params || {},
          tabId: req.tabId,
        });
      } else if (cmd === "batch") {
        resp = await chrome.runtime.sendMessage({
          cmd: "batch",
          commands: req.commands,
          tabId: req.tabId,
        });
      } else if (cmd === "tabs") {
        resp = await chrome.runtime.sendMessage({ cmd: "tabs", method: req.method, tabId: req.tabId });
      } else {
        resp = { ok: false, error: "unknown cmd: " + cmd };
      }
      el.textContent = JSON.stringify(resp);
    } catch (e) {
      el.textContent = JSON.stringify({ ok: false, error: e.message });
    }
  }
})();
