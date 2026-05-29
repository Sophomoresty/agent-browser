"""React introspection and Web Vitals commands."""

from __future__ import annotations

import argparse

from agent_browser import cdp
from agent_browser.commands.page import select_tab
from agent_browser.config import BRIDGE_PORT
from agent_browser.envelope import emit, make

REACT_TREE_SCRIPT = r"""
(() => {
  const hook = window.__REACT_DEVTOOLS_GLOBAL_HOOK__;
  const fiberRoots = [];
  if (hook && hook.getFiberRoots) {
    for (const renderer of hook.getFiberRoots(1) || []) fiberRoots.push(renderer);
  }
  if (!fiberRoots.length) {
    const containers = document.querySelectorAll('[data-reactroot],[id="root"],[id="app"],[id="__next"]');
    for (const c of containers) {
      const key = Object.keys(c).find(k => k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$'));
      if (key) fiberRoots.push(c[key]);
    }
  }
  if (!fiberRoots.length) return {ok: false, error: 'no_react_detected'};

  function walkFiber(fiber, depth, maxDepth) {
    if (!fiber || depth > maxDepth) return null;
    const name = fiber.type ? (typeof fiber.type === 'string' ? fiber.type : fiber.type.displayName || fiber.type.name || 'Anonymous') : null;
    const props = fiber.memoizedProps ? Object.keys(fiber.memoizedProps).filter(k => k !== 'children').slice(0, 10) : [];
    const stateKeys = fiber.memoizedState ? ['hasState'] : [];
    const children = [];
    let child = fiber.child;
    while (child) {
      const c = walkFiber(child, depth + 1, maxDepth);
      if (c && c.name) children.push(c);
      child = child.sibling;
    }
    if (!name && children.length === 0) return null;
    return {name, props, stateKeys, children: children.slice(0, 20), depth};
  }

  const root = fiberRoots[0];
  const fiber = root.current || root.stateNode || root;
  const tree = walkFiber(fiber, 0, 8);
  return {ok: true, tree, rootType: typeof root.current ? 'fiberRoot' : 'legacy'};
})()
"""

WEB_VITALS_SCRIPT = r"""
(() => {
  const vitals = {};
  const entries = performance.getEntriesByType('navigation');
  if (entries.length) {
    const nav = entries[0];
    vitals.ttfb = Math.round(nav.responseStart - nav.requestStart);
    vitals.fcp = 0;
    vitals.domContentLoaded = Math.round(nav.domContentLoadedEventEnd - nav.startTime);
    vitals.load = Math.round(nav.loadEventEnd - nav.startTime);
  }
  const paintEntries = performance.getEntriesByType('paint');
  for (const p of paintEntries) {
    if (p.name === 'first-contentful-paint') vitals.fcp = Math.round(p.startTime);
  }
  const lcpEntries = performance.getEntriesByType('largest-contentful-paint');
  if (lcpEntries.length) vitals.lcp = Math.round(lcpEntries[lcpEntries.length - 1].startTime);
  const layoutShifts = performance.getEntriesByType('layout-shift');
  vitals.cls = Math.round(layoutShifts.reduce((sum, e) => sum + (e.hadRecentInput ? 0 : e.value), 0) * 1000) / 1000;
  vitals.resourceCount = performance.getEntriesByType('resource').length;
  vitals.timestamp = Date.now();
  return {ok: true, vitals};
})()
"""


def cmd_react(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    selected = select_tab(port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None))
    if not selected.get("ok"):
        return emit(make(False, "react", "tab not found", data=selected), compact=args.compact)
    tab = selected["tab"]

    react_cmd = getattr(args, "react_command", "tree")
    if react_cmd == "tree":
        result = cdp.eval_tab(port, tab["id"], REACT_TREE_SCRIPT, timeout=10)
        value = result.get("response", {}).get("result", {}).get("result", {}).get("value")
        ok = isinstance(value, dict) and value.get("ok")
        return emit(
            make(
                ok,
                "react",
                "react tree extracted" if ok else "no react detected",
                data=value or {"error": "eval_failed"},
            ),
            compact=args.compact,
        )

    return emit(make(False, "react", f"unknown react command: {react_cmd}"), compact=args.compact)


def cmd_perf(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    selected = select_tab(port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None))
    if not selected.get("ok"):
        return emit(make(False, "perf", "tab not found", data=selected), compact=args.compact)
    tab = selected["tab"]

    perf_cmd = getattr(args, "perf_command", "vitals")
    if perf_cmd == "vitals":
        result = cdp.eval_tab(port, tab["id"], WEB_VITALS_SCRIPT, timeout=10)
        value = result.get("response", {}).get("result", {}).get("result", {}).get("value")
        ok = isinstance(value, dict) and value.get("ok")
        return emit(
            make(
                ok,
                "perf",
                "web vitals collected" if ok else "vitals collection failed",
                data=value or {"error": "eval_failed"},
            ),
            compact=args.compact,
        )

    return emit(make(False, "perf", f"unknown perf command: {perf_cmd}"), compact=args.compact)
