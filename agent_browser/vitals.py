"""Web Vitals collection — LCP, CLS, TTFB, FCP, INP via CDP injection."""

from __future__ import annotations

import json
from typing import Any

from agent_browser.transport import ws_cdp_call

_VITALS_SCRIPT = """
(function() {
  var metrics = {};

  // TTFB
  var nav = performance.getEntriesByType('navigation')[0];
  if (nav) {
    metrics.ttfb_ms = Math.round(nav.responseStart - nav.requestStart);
  }

  // FCP
  var fcp = performance.getEntriesByType('paint').find(function(e) { return e.name === 'first-contentful-paint'; });
  if (fcp) {
    metrics.fcp_ms = Math.round(fcp.startTime);
  }

  // LCP (from PerformanceObserver entries if available)
  var lcpEntries = performance.getEntriesByType('largest-contentful-paint');
  if (lcpEntries && lcpEntries.length > 0) {
    metrics.lcp_ms = Math.round(lcpEntries[lcpEntries.length - 1].startTime);
  } else {
    // Fallback: use load event timing
    var loadTime = performance.timing ? performance.timing.loadEventEnd - performance.timing.navigationStart : 0;
    if (loadTime > 0) metrics.lcp_ms = loadTime;
  }

  // CLS (from layout-shift entries)
  var clsEntries = performance.getEntriesByType('layout-shift');
  if (clsEntries && clsEntries.length > 0) {
    var cls = 0;
    clsEntries.forEach(function(e) { if (!e.hadRecentInput) cls += e.value; });
    metrics.cls = Math.round(cls * 1000) / 1000;
  } else {
    metrics.cls = 0;
  }

  // INP approximation (from event timing)
  var eventEntries = performance.getEntriesByType('event');
  if (eventEntries && eventEntries.length > 0) {
    var maxDuration = 0;
    eventEntries.forEach(function(e) { if (e.duration > maxDuration) maxDuration = e.duration; });
    metrics.inp_ms = Math.round(maxDuration);
  }

  // Ratings
  metrics.ratings = {};
  if (metrics.lcp_ms !== undefined) {
    metrics.ratings.lcp = metrics.lcp_ms <= 2500 ? 'good' : metrics.lcp_ms <= 4000 ? 'needs-improvement' : 'poor';
  }
  if (metrics.fcp_ms !== undefined) {
    metrics.ratings.fcp = metrics.fcp_ms <= 1800 ? 'good' : metrics.fcp_ms <= 3000 ? 'needs-improvement' : 'poor';
  }
  if (metrics.cls !== undefined) {
    metrics.ratings.cls = metrics.cls <= 0.1 ? 'good' : metrics.cls <= 0.25 ? 'needs-improvement' : 'poor';
  }
  if (metrics.ttfb_ms !== undefined) {
    metrics.ratings.ttfb = metrics.ttfb_ms <= 800 ? 'good' : metrics.ttfb_ms <= 1800 ? 'needs-improvement' : 'poor';
  }
  if (metrics.inp_ms !== undefined) {
    metrics.ratings.inp = metrics.inp_ms <= 200 ? 'good' : metrics.inp_ms <= 500 ? 'needs-improvement' : 'poor';
  }

  return JSON.stringify(metrics);
})();
"""


def collect_vitals(target_id: str, *, chrome_port: int = 19221) -> dict[str, Any]:
    result = ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {
            "expression": _VITALS_SCRIPT,
            "returnByValue": True,
        },
        chrome_port=chrome_port,
    )

    if not result.get("ok"):
        return {"ok": False, "error": result.get("error", "CDP call failed")}

    value = result.get("response", {}).get("result", {}).get("result", {}).get("value", "{}")
    try:
        metrics = json.loads(value) if isinstance(value, str) else value
        return {"ok": True, "vitals": metrics}
    except Exception:
        return {"ok": False, "error": "failed to parse vitals"}
