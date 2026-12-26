"""Screenshot command with ref annotation overlay."""

from __future__ import annotations

import argparse
import base64
import json
import time
from pathlib import Path
from typing import Any

from agent_browser import cdp
from agent_browser.commands.page import select_tab
from agent_browser.config import ARTIFACT_DIR
from agent_browser.envelope import emit, make
from agent_browser.state import read_refs


def _get_ref_positions(port: int, target_id: str, full: bool) -> list[dict[str, Any]]:
    """Use the same observed nodes as do. Never generate a second numbering."""
    state = read_refs(port=port)
    if state.get("targetId") != target_id or not state.get("snapshotId"):
        return []
    args = {"token": state["snapshotId"], "refs": [r["ref"] for r in state["refs"]], "full": full}
    script = """
(({token,refs,full}) => {
  const scale = window.devicePixelRatio || 1;
  const out = [];
  for (const ref of refs) {
    const e = window.__ab_simphtml?.resolve?.({ref,token});
    if (!e) continue;
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height || e.getClientRects().length === 0) continue;
    const x = r.left + (full ? scrollX : 0), y = r.top + (full ? scrollY : 0);
    out.push({ref,x:Math.round(x*scale),y:Math.round(y*scale),w:Math.round(r.width*scale),h:Math.round(r.height*scale)});
  }
  return out;
})(__ARGS__)
"""
    result = cdp.eval_tab(port, target_id, script.replace("__ARGS__", json.dumps(args)), timeout=8)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value")
    return value if isinstance(value, list) else []


def _annotate_image(png_bytes: bytes, positions: list[dict[str, Any]]) -> tuple[bytes, list[str]]:
    import io

    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return png_bytes, []
    if not positions:
        return png_bytes, []

    with Image.open(io.BytesIO(png_bytes)) as img:
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default(size=12)
        drawn = []
        for pos in positions:
            x, y, w, h = pos["x"], pos["y"], pos["w"], pos["h"]
            if w <= 0 or h <= 0 or x + w <= 0 or y + h <= 0 or x >= img.width or y >= img.height:
                continue
            color = "#164dbc"
            draw.rectangle([x, y, x + w - 1, y + h - 1], outline=color, width=2)
            ref = pos["ref"]
            width = int(draw.textlength(ref, font=font)) + 8
            left, top = max(0, min(x, img.width - width)), max(0, min(y - 17, img.height - 17))
            draw.rectangle([left, top, left + width, top + 16], fill=color)
            draw.text((left + 4, top + 1), ref, fill="white", font=font)
            drawn.append(ref)
        if not drawn:
            return png_bytes, []
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=3)
        return buf.getvalue(), drawn


def cmd_screenshot(args: argparse.Namespace) -> int:
    from agent_browser.facade_common import emit_route_failure, reject_live_label, resolve_command_port

    route = resolve_command_port(args)
    if not route["ok"]:
        return emit_route_failure("screenshot", route, args)
    if route.get("live_label"):
        return reject_live_label("screenshot", args)
    port = route["port"]
    selected = select_tab(
        port, url=getattr(args, "url", None), target_id=getattr(args, "tab", None) or getattr(args, "target_id", None)
    )
    if not selected.get("ok"):
        return emit(
            make(
                False,
                "screenshot",
                "tab not found",
                data=selected,
                failure={
                    "error_class": "tab_not_found",
                    "symptoms": ["no matching/open page tab"],
                    "recovery": {"command": "br go <url>"},
                },
            ),
        )
    tab = selected["tab"]

    params: dict[str, Any] = {"format": "png"}
    if getattr(args, "full_page", False):
        metrics = cdp.tab_cdp_call(
            port, tab["id"], "Page.getLayoutMetrics", {}, timeout=float(getattr(args, "timeout", 15.0) or 15.0)
        )
        layout = metrics.get("response", {}).get("result", {}) or {}
        content_size = layout.get("cssContentSize") or layout.get("contentSize")
        if not content_size:
            return emit(
                make(
                    False,
                    "screenshot",
                    "full page dimensions unavailable",
                    failure={"error_class": "layout_unavailable"},
                )
            )
        params["captureBeyondViewport"] = True
        params["clip"] = {"x": 0, "y": 0, "width": content_size["width"], "height": content_size["height"], "scale": 1}

    full = bool(getattr(args, "full_page", False))
    positions = _get_ref_positions(port, tab["id"], full) if getattr(args, "annotate", True) else []
    # Screenshots (esp. full-page) can take longer than the default CDP timeout;
    # use the command's --timeout (default 15s) and retry once on a transient miss.
    cap_timeout = float(getattr(args, "timeout", 15.0) or 15.0)
    result = cdp.tab_cdp_call(port, tab["id"], "Page.captureScreenshot", params, timeout=cap_timeout)
    b64_data = (result.get("response", {}).get("result", {}) or {}).get("data", "")
    if not b64_data:
        result = cdp.tab_cdp_call(port, tab["id"], "Page.captureScreenshot", params, timeout=cap_timeout)
        b64_data = (result.get("response", {}).get("result", {}) or {}).get("data", "")
    if not b64_data:
        return emit(
            make(
                False,
                "screenshot",
                "capture failed",
                data={"raw": result},
                failure={
                    "error_class": "capture_failed",
                    "symptoms": ["Page.captureScreenshot returned no data"],
                    "recovery": {"command": "br screenshot --no-annotate -o <path>"},
                },
            ),
        )

    png_bytes = base64.b64decode(b64_data)

    drawn = []
    if positions and _get_ref_positions(port, tab["id"], full) == positions:
        png_bytes, drawn = _annotate_image(png_bytes, positions)

    output_path = getattr(args, "output", None)
    if not output_path:
        artifact_dir = ARTIFACT_DIR / "screenshot" / time.strftime("%Y%m%d-%H%M%S")
        artifact_dir.mkdir(parents=True, exist_ok=True)
        output_path = str(artifact_dir / "screenshot.png")

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(png_bytes)

    data = {
        "path": output_path,
        "bytes": len(png_bytes),
        "annotated": bool(drawn),
        **({"annotatedRefs": drawn} if drawn else {}),
        "full_page": getattr(args, "full_page", False),
        "url": tab.get("url"),
    }
    if selected.get("fellBackToSticky"):
        data["note"] = f"requested target {selected.get('staleTargetId')} was gone; captured the current page instead"

    # --inline returns the PNG as a base64 data URI so an agent can view it in one
    # step without a separate file read. Capped so a huge full-page shot doesn't
    # blow up the context; suggests a re-run with a clip/non-full-page on overflow.
    if getattr(args, "inline", False):
        b64_out = base64.b64encode(png_bytes).decode("ascii")
        max_b64 = int(getattr(args, "inline_max_bytes", 0) or 1_500_000)
        if len(b64_out) > max_b64:
            data["inlineHint"] = (
                f"saved {output_path} ({len(png_bytes)} bytes); too large to inline ({len(b64_out)}b64 > {max_b64}); read the file or use --no-annotate / a smaller viewport"
            )
            data["inlineSkipped"] = True
            return emit(
                make(
                    True,
                    "screenshot",
                    "screenshot captured (inline skipped: too large)",
                    data=data,
                    artifacts=[{"path": output_path, "kind": "screenshot", "bytes": len(png_bytes)}],
                ),
            )
        data["dataUri"] = f"data:image/png;base64,{b64_out}"
        return emit(
            make(
                True,
                "screenshot",
                "screenshot captured",
                data=data,
                artifacts=[{"path": output_path, "kind": "screenshot", "bytes": len(png_bytes)}],
            ),
        )

    return emit(
        make(
            True,
            "screenshot",
            "screenshot captured",
            data=data,
            artifacts=[{"path": output_path, "kind": "screenshot", "bytes": len(png_bytes)}],
        ),
    )
