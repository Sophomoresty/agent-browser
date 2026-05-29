"""React/Vue/Svelte inspector — extract component tree via CDP."""

from __future__ import annotations

import json
from typing import Any

from agent_browser.transport import ws_cdp_call

_REACT_INSPECT_SCRIPT = """
(function() {
  function findReactRoot() {
    var candidates = ['#root', '#app', '#__next', '[data-reactroot]', '#react-root'];
    for (var i = 0; i < candidates.length; i++) {
      var el = document.querySelector(candidates[i]);
      if (el) {
        var keys = Object.keys(el);
        for (var j = 0; j < keys.length; j++) {
          if (keys[j].startsWith('__reactFiber$') || keys[j].startsWith('__reactInternalInstance$')) {
            return {el: el, fiberKey: keys[j]};
          }
        }
        if (el._reactRootContainer) {
          return {el: el, root: el._reactRootContainer};
        }
      }
    }
    var all = document.querySelectorAll('*');
    for (var i = 0; i < Math.min(all.length, 100); i++) {
      var keys = Object.keys(all[i]);
      for (var j = 0; j < keys.length; j++) {
        if (keys[j].startsWith('__reactFiber$')) {
          return {el: all[i], fiberKey: keys[j]};
        }
      }
    }
    return null;
  }

  function walkFiber(fiber, depth, maxDepth) {
    if (!fiber || depth > maxDepth) return null;
    var name = '';
    if (fiber.type) {
      name = fiber.type.displayName || fiber.type.name || (typeof fiber.type === 'string' ? fiber.type : '');
    }
    if (!name) name = 'Anonymous';
    var node = {name: name, depth: depth, children: []};
    if (fiber.memoizedProps && typeof fiber.memoizedProps === 'object') {
      var props = {};
      var keys = Object.keys(fiber.memoizedProps).slice(0, 5);
      for (var i = 0; i < keys.length; i++) {
        var v = fiber.memoizedProps[keys[i]];
        if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
          props[keys[i]] = v;
        }
      }
      if (Object.keys(props).length > 0) node.props = props;
    }
    var child = fiber.child;
    while (child) {
      var childNode = walkFiber(child, depth + 1, maxDepth);
      if (childNode && childNode.name !== 'Anonymous') node.children.push(childNode);
      child = child.sibling;
    }
    return node;
  }

  var found = findReactRoot();
  if (!found) return JSON.stringify({ok: false, error: 'no React root found'});
  var fiber;
  if (found.fiberKey) {
    fiber = found.el[found.fiberKey];
  } else if (found.root) {
    fiber = found.root._internalRoot ? found.root._internalRoot.current : null;
  }
  if (!fiber) return JSON.stringify({ok: false, error: 'cannot access fiber tree'});
  var tree = walkFiber(fiber, 0, MAXDEPTH);
  return JSON.stringify({ok: true, framework: 'react', tree: tree});
})();
"""

_VUE_INSPECT_SCRIPT = """
(function() {
  var app = document.querySelector('#app') || document.querySelector('[data-v-app]');
  if (!app || !app.__vue_app__) return JSON.stringify({ok: false, error: 'no Vue app found'});
  var instance = app.__vue_app__._instance;
  if (!instance) return JSON.stringify({ok: false, error: 'no Vue instance'});
  function walk(inst, depth, maxDepth) {
    if (!inst || depth > maxDepth) return null;
    var name = inst.type ? (inst.type.name || inst.type.__name || 'Anonymous') : 'Root';
    var node = {name: name, depth: depth, children: []};
    var subtree = inst.subTree;
    if (subtree && subtree.component) {
      var child = walk(subtree.component, depth + 1, maxDepth);
      if (child) node.children.push(child);
    }
    return node;
  }
  var tree = walk(instance, 0, MAXDEPTH);
  return JSON.stringify({ok: true, framework: 'vue', tree: tree});
})();
"""


def inspect_react(target_id: str, *, max_depth: int = 5, chrome_port: int = 19221) -> dict[str, Any]:
    script = _REACT_INSPECT_SCRIPT.replace("MAXDEPTH", str(max_depth))
    result = ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {
            "expression": script,
            "returnByValue": True,
        },
        chrome_port=chrome_port,
    )
    return _parse_inspect_result(result)


def inspect_vue(target_id: str, *, max_depth: int = 5, chrome_port: int = 19221) -> dict[str, Any]:
    script = _VUE_INSPECT_SCRIPT.replace("MAXDEPTH", str(max_depth))
    result = ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {
            "expression": script,
            "returnByValue": True,
        },
        chrome_port=chrome_port,
    )
    return _parse_inspect_result(result)


def inspect_auto(target_id: str, *, max_depth: int = 5, chrome_port: int = 19221) -> dict[str, Any]:
    react = inspect_react(target_id, max_depth=max_depth, chrome_port=chrome_port)
    if react.get("ok"):
        return react
    vue = inspect_vue(target_id, max_depth=max_depth, chrome_port=chrome_port)
    if vue.get("ok"):
        return vue
    return {"ok": False, "error": "no supported framework detected (React/Vue)"}


def _parse_inspect_result(result: dict) -> dict[str, Any]:
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error", "CDP call failed")}
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value", "")
    try:
        data = json.loads(value) if isinstance(value, str) else value
        return data
    except Exception:
        return {"ok": False, "error": "failed to parse inspector output"}
