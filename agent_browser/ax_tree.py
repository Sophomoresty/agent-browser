"""Accessibility tree snapshot — CDP-based ref generation using Chrome's AX tree.

Inspired by vercel-labs/agent-browser approach:
- Uses Accessibility.getFullAXTree for semantic element discovery
- Assigns refs based on role+name, not DOM order
- Detects cursor-interactive elements via JS injection
- Provides stable refs across page mutations
"""

from __future__ import annotations

from typing import Any

from agent_browser.transport import ws_cdp_call

INTERACTIVE_ROLES = frozenset(
    [
        "button",
        "link",
        "textbox",
        "checkbox",
        "radio",
        "combobox",
        "menuitem",
        "tab",
        "switch",
        "slider",
        "spinbutton",
        "searchbox",
        "option",
        "menuitemcheckbox",
        "menuitemradio",
        "treeitem",
    ]
)

CONTENT_ROLES = frozenset(
    [
        "heading",
        "cell",
        "listitem",
        "img",
        "figure",
        "paragraph",
        "blockquote",
        "code",
        "navigation",
        "banner",
        "main",
    ]
)

SKIP_ROLES = frozenset(
    [
        "none",
        "presentation",
        "generic",
        "group",
        "LineBreak",
        "InlineTextBox",
        "StaticText",
    ]
)


def get_ax_snapshot(
    target_id: str, *, chrome_port: int = 19221, interactive_only: bool = False, max_depth: int = 0
) -> dict[str, Any]:
    """Get accessibility tree snapshot with stable refs."""
    result = ws_cdp_call(target_id, "Accessibility.getFullAXTree", {}, chrome_port=chrome_port, timeout=15.0)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error", "AX tree fetch failed")}

    nodes = result.get("response", {}).get("result", {}).get("nodes", [])
    if not nodes:
        return {"ok": False, "error": "empty AX tree"}

    cursor_interactive = _detect_cursor_interactive(target_id, chrome_port)

    refs = []
    ref_counter = 1
    tree_lines = []

    for node in nodes:
        role = _get_prop(node, "role", "")
        name = _get_prop(node, "name", "")
        node.get("nodeId", "")
        backend_id = node.get("backendDOMNodeId", 0)
        ignored = node.get("ignored", False)

        if ignored or role in SKIP_ROLES:
            continue

        is_interactive = role in INTERACTIVE_ROLES
        is_content = role in CONTENT_ROLES and name.strip()
        is_cursor = backend_id in cursor_interactive

        if not is_interactive and not is_content and not is_cursor and interactive_only:
            continue

        should_ref = is_interactive or is_cursor
        ref_label = ""

        if should_ref:
            ref_label = f"@e{ref_counter}"
            refs.append(
                {
                    "ref": ref_label,
                    "role": role,
                    "name": name[:80],
                    "backendNodeId": backend_id,
                    "interactive": True,
                }
            )
            ref_counter += 1
        elif is_content:
            ref_label = f"@e{ref_counter}"
            refs.append(
                {
                    "ref": ref_label,
                    "role": role,
                    "name": name[:80],
                    "backendNodeId": backend_id,
                    "interactive": False,
                }
            )
            ref_counter += 1

        props = _format_properties(node)
        line = f"{ref_label} [{role}]" if ref_label else f"  [{role}]"
        if name:
            line += f' "{name[:60]}"'
        if props:
            line += f" {props}"
        tree_lines.append(line)

        if max_depth > 0 and len(tree_lines) > max_depth * 20:
            break

    return {
        "ok": True,
        "refs": refs,
        "tree": tree_lines[:200],
        "total_nodes": len(nodes),
        "ref_count": len(refs),
        "interactive_count": sum(1 for r in refs if r.get("interactive")),
    }


def _detect_cursor_interactive(target_id: str, chrome_port: int) -> set[int]:
    """Detect elements with cursor:pointer/onclick/tabindex that aren't natively interactive."""
    script = """
(() => {
  const native = new Set(['A','BUTTON','INPUT','SELECT','TEXTAREA','SUMMARY','DETAILS']);
  const results = [];
  const seen = new Set();
  for (const el of document.querySelectorAll('*')) {
    if (native.has(el.tagName)) continue;
    const dominated = el.closest('a,button,input,select,textarea');
    if (dominated) continue;
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) continue;
    const isCursor = style.cursor === 'pointer';
    const hasClick = el.hasAttribute('onclick') || el.hasAttribute('ng-click') || el.hasAttribute('@click');
    const hasTabindex = el.tabIndex >= 0 && el.tabIndex !== -1;
    const isEditable = el.isContentEditable;
    if (isCursor || hasClick || hasTabindex || isEditable) {
      // Deduplicate: skip if parent already has cursor:pointer (inherited)
      if (isCursor && !hasClick && !hasTabindex && !isEditable) {
        const parent = el.parentElement;
        if (parent && getComputedStyle(parent).cursor === 'pointer') continue;
      }
      results.push(el);
    }
  }
  // Resolve backendNodeIds
  return results.slice(0, 50).map(el => {
    el.setAttribute('data-__ab-ci', '1');
    return null;
  });
})()
"""
    ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {"expression": script, "returnByValue": True},
        chrome_port=chrome_port,
        timeout=10.0,
    )

    # Get backendNodeIds for marked elements
    ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {
            "expression": """
(() => {
  const marked = document.querySelectorAll('[data-__ab-ci]');
  const ids = [];
  marked.forEach(el => {
    el.removeAttribute('data-__ab-ci');
  });
  return marked.length;
})()
""",
            "returnByValue": True,
        },
        chrome_port=chrome_port,
        timeout=5.0,
    )

    # Use DOM.querySelectorAll + DOM.describeNode for backend IDs
    qs_result = ws_cdp_call(target_id, "DOM.getDocument", {"depth": 0}, chrome_port=chrome_port, timeout=5.0)
    if not qs_result.get("ok"):
        return set()

    root_id = qs_result.get("response", {}).get("result", {}).get("root", {}).get("nodeId", 0)
    if not root_id:
        return set()

    search_result = ws_cdp_call(
        target_id,
        "DOM.querySelectorAll",
        {"nodeId": root_id, "selector": "[data-__ab-ci]"},
        chrome_port=chrome_port,
        timeout=5.0,
    )

    node_ids = search_result.get("response", {}).get("result", {}).get("nodeIds", [])
    backend_ids = set()

    for nid in node_ids[:50]:
        desc = ws_cdp_call(target_id, "DOM.describeNode", {"nodeId": nid}, chrome_port=chrome_port, timeout=3.0)
        if desc.get("ok"):
            bid = desc.get("response", {}).get("result", {}).get("node", {}).get("backendNodeId", 0)
            if bid:
                backend_ids.add(bid)

    # Cleanup markers
    ws_cdp_call(
        target_id,
        "Runtime.evaluate",
        {
            "expression": "document.querySelectorAll('[data-__ab-ci]').forEach(e=>e.removeAttribute('data-__ab-ci'))",
            "returnByValue": True,
        },
        chrome_port=chrome_port,
        timeout=3.0,
    )

    return backend_ids


def _get_prop(node: dict, key: str, default: str = "") -> str:
    """Extract a property value from AX node."""
    if key == "role":
        role_obj = node.get("role", {})
        return role_obj.get("value", default) if isinstance(role_obj, dict) else default
    if key == "name":
        name_obj = node.get("name", {})
        return name_obj.get("value", default) if isinstance(name_obj, dict) else default
    props = node.get("properties", [])
    for prop in props:
        if prop.get("name") == key:
            val = prop.get("value", {})
            return val.get("value", default) if isinstance(val, dict) else str(val)
    return default


def _format_properties(node: dict) -> str:
    """Format relevant AX properties for display."""
    parts = []
    props = node.get("properties", [])
    for prop in props:
        name = prop.get("name", "")
        if name in ("checked", "disabled", "expanded", "selected", "required"):
            val = prop.get("value", {})
            v = val.get("value") if isinstance(val, dict) else val
            if v and v != "false":
                parts.append(f"{name}={v}")
    return " ".join(parts)
