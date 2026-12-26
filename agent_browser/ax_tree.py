"""Read-only AX diagnostics. AX order is unrelated to actionable DOM references."""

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
    ["heading", "cell", "listitem", "img", "figure", "paragraph", "blockquote", "code", "navigation", "banner", "main"]
)

SKIP_ROLES = frozenset(["none", "presentation", "generic", "group", "LineBreak", "InlineTextBox", "StaticText"])


def get_ax_snapshot(
    target_id: str, *, chrome_port: int = 19221, interactive_only: bool = False, max_depth: int = 0, limit: int = 80
) -> dict[str, Any]:
    params = {"depth": max_depth} if max_depth else {}
    result = ws_cdp_call(target_id, "Accessibility.getFullAXTree", params, chrome_port=chrome_port, timeout=15.0)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error", "AX tree fetch failed")}

    nodes = result.get("response", {}).get("result", {}).get("nodes", [])
    if not nodes:
        return {"ok": False, "error": "empty AX tree"}

    refs, tree = [], []
    truncated = False
    for node in nodes:
        role, name = _get_prop(node, "role"), _get_prop(node, "name")
        if node.get("ignored") or role in SKIP_ROLES:
            continue
        interactive = role in INTERACTIVE_ROLES
        relevant = interactive or (role in CONTENT_ROLES and name.strip())
        if interactive_only and not relevant:
            continue
        if len(tree) == limit:
            truncated = True
            break
        label = ""
        if relevant:
            label = f"@a{len(refs) + 1}"
            refs.append(
                {
                    "ref": label,
                    "role": role,
                    "name": name[:80],
                    "interactive": interactive,
                    "backendNodeId": node.get("backendDOMNodeId", 0),
                }
            )
        tree.append(
            " ".join(filter(None, (label, f"[{role}]", f'"{name[:60]}"' if name else "", _format_properties(node))))
        )
    return {
        "ok": True,
        "tree": tree,
        "refs": refs,
        "total_nodes": len(nodes),
        "ref_count": len(refs),
        "interactive_count": sum(1 for r in refs if r["interactive"]),
        "truncated": truncated,
    }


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
