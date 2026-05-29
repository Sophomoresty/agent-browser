"""SPA navigation detection — pushState/popState/hashchange hooks."""

from __future__ import annotations

import time
from typing import Any

from agent_browser.transport import ws_cdp_call

_SPA_INJECT_SCRIPT = """
(function() {
  if (window.__AB_SPA_HOOKED__) return;
  window.__AB_SPA_HOOKED__ = true;
  window.__AB_NAV_EVENTS__ = [];

  const origPush = history.pushState;
  history.pushState = function() {
    origPush.apply(this, arguments);
    window.__AB_NAV_EVENTS__.push({type:'pushState', url:location.href, ts:Date.now()});
  };

  const origReplace = history.replaceState;
  history.replaceState = function() {
    origReplace.apply(this, arguments);
    window.__AB_NAV_EVENTS__.push({type:'replaceState', url:location.href, ts:Date.now()});
  };

  window.addEventListener('popstate', function() {
    window.__AB_NAV_EVENTS__.push({type:'popstate', url:location.href, ts:Date.now()});
  });

  window.addEventListener('hashchange', function() {
    window.__AB_NAV_EVENTS__.push({type:'hashchange', url:location.href, ts:Date.now()});
  });
})();
"""

_CHECK_NAV_SCRIPT = """
(function() {
  var events = window.__AB_NAV_EVENTS__ || [];
  window.__AB_NAV_EVENTS__ = [];
  return JSON.stringify({events: events, currentUrl: location.href});
})();
"""


def inject_spa_hooks(target_id: str, chrome_port: int = 19221) -> dict[str, Any]:
    result = ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {
            "expression": _SPA_INJECT_SCRIPT,
            "returnByValue": True,
        },
        chrome_port=chrome_port,
    )
    return {"ok": result.get("ok", False), "injected": True}


def check_navigation(target_id: str, chrome_port: int = 19221) -> dict[str, Any]:
    result = ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {
            "expression": _CHECK_NAV_SCRIPT,
            "returnByValue": True,
        },
        chrome_port=chrome_port,
    )

    if not result.get("ok"):
        return {"navigation_detected": False, "events": [], "error": result.get("error")}

    value = result.get("response", {}).get("result", {}).get("result", {}).get("value", "{}")
    try:
        import json

        data = json.loads(value) if isinstance(value, str) else value
    except Exception:
        data = {}

    events = data.get("events", [])
    return {
        "navigation_detected": len(events) > 0,
        "events": events,
        "current_url": data.get("currentUrl", ""),
    }


def wait_for_navigation(target_id: str, *, timeout: float = 10.0, chrome_port: int = 19221) -> dict[str, Any]:
    inject_spa_hooks(target_id, chrome_port)
    deadline = time.time() + timeout
    while time.time() < deadline:
        nav = check_navigation(target_id, chrome_port)
        if nav.get("navigation_detected"):
            return nav
        time.sleep(0.3)
    return {"navigation_detected": False, "events": [], "timeout": True}
