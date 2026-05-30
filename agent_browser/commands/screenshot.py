"""Screenshot command with ref annotation overlay."""

from __future__ import annotations

import argparse
import base64
import time
from pathlib import Path
from typing import Any

from agent_browser import cdp
from agent_browser.agent_output import emit_agent, emit_agent_error, is_agent_mode
from agent_browser.commands.page import select_tab
from agent_browser.config import ARTIFACT_DIR, BRIDGE_PORT
from agent_browser.envelope import emit, make


def _get_ref_positions(port: int, target_id: str) -> list[dict[str, Any]]:
    script = r"""
(() => {
  const visible = (e) => { const s=getComputedStyle(e),r=e.getBoundingClientRect(); return s.visibility!=='hidden'&&s.display!=='none'&&r.width>0&&r.height>0; };
  const dpr = window.devicePixelRatio || 1;
  const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick],[tabindex]')).filter(visible).slice(0,160);
  return {dpr, refs: nodes.map((e,i) => {
    const r = e.getBoundingClientRect();
    return {ref:'@e'+(i+1), x:Math.round(r.x*dpr), y:Math.round(r.y*dpr), w:Math.round(r.width*dpr), h:Math.round(r.height*dpr), tag:e.tagName.toLowerCase(), text:(e.innerText||e.value||e.placeholder||'').trim().slice(0,30)};
  })};
})()
"""
    result = cdp.eval_tab(port, target_id, script, timeout=8)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value")
    if isinstance(value, dict):
        return value.get("refs", [])
    if isinstance(value, list):
        return value
    return []


def _annotate_image(png_bytes: bytes, positions: list[dict[str, Any]]) -> bytes:
    try:
        import io

        from PIL import Image, ImageDraw, ImageFont

        img = Image.open(io.BytesIO(png_bytes))
        draw = ImageDraw.Draw(img, "RGBA")
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 12)
        except Exception:
            font = ImageFont.load_default()

        colors = [
            (255, 59, 48, 200),  # red
            (0, 122, 255, 200),  # blue
            (52, 199, 89, 200),  # green
            (255, 149, 0, 200),  # orange
            (175, 82, 222, 200),  # purple
        ]

        for i, pos in enumerate(positions):
            x, y, w, h = pos["x"], pos["y"], pos["w"], pos["h"]
            if x < 0 or y < 0 or w <= 0 or h <= 0:
                continue
            ref_num = pos["ref"].replace("@e", "")
            color = colors[i % len(colors)]
            draw.rectangle([x, y, x + w, y + h], outline=color[:3], width=2)
            label_w = len(ref_num) * 8 + 8
            label_h = 16
            text_x, text_y = x, max(0, y - label_h)
            draw.rectangle([text_x, text_y, text_x + label_w, text_y + label_h], fill=color[:3] + (220,))
            draw.text((text_x + 4, text_y + 1), ref_num, fill=(255, 255, 255), font=font)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except ImportError:
        return png_bytes


def cmd_screenshot(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT)
    selected = select_tab(port, url=getattr(args, "url", None), target_id=getattr(args, "target_id", None))
    if not selected.get("ok"):
        if is_agent_mode(args):
            return emit_agent_error("no page to screenshot. Use: ab go <url>")
        return emit(
            make(
                False,
                "screenshot",
                "tab not found",
                data=selected,
                failure={
                    "error_class": "tab_not_found",
                    "symptoms": ["no matching/open page tab"],
                    "recovery": {"command": "agent-browser-cli go <url> --agent"},
                },
            ),
            compact=args.compact,
        )
    tab = selected["tab"]

    params: dict[str, Any] = {"format": "png"}
    if getattr(args, "full_page", False):
        metrics = cdp.tab_cdp_call(
            port, tab["id"], "Page.getLayoutMetrics", {}, timeout=float(getattr(args, "timeout", 15.0) or 15.0)
        )
        content_size = (metrics.get("response", {}).get("result", {}) or {}).get("contentSize", {})
        if content_size:
            params["clip"] = {
                "x": 0,
                "y": 0,
                "width": content_size.get("width", 1280),
                "height": content_size.get("height", 800),
                "scale": 1,
            }

    # Screenshots (esp. full-page) can take longer than the default CDP timeout;
    # use the command's --timeout (default 15s) and retry once on a transient miss.
    cap_timeout = float(getattr(args, "timeout", 15.0) or 15.0)
    result = cdp.tab_cdp_call(port, tab["id"], "Page.captureScreenshot", params, timeout=cap_timeout)
    b64_data = (result.get("response", {}).get("result", {}) or {}).get("data", "")
    if not b64_data:
        result = cdp.tab_cdp_call(port, tab["id"], "Page.captureScreenshot", params, timeout=cap_timeout)
        b64_data = (result.get("response", {}).get("result", {}) or {}).get("data", "")
    if not b64_data:
        if is_agent_mode(args):
            return emit_agent_error("screenshot capture failed (CDP timeout); retry, or try --no-annotate")
        return emit(
            make(
                False,
                "screenshot",
                "capture failed",
                data={"raw": result},
                failure={
                    "error_class": "capture_failed",
                    "symptoms": ["Page.captureScreenshot returned no data"],
                    "recovery": {"command": "agent-browser-cli screenshot --no-annotate -o <path>"},
                },
            ),
            compact=args.compact,
        )

    png_bytes = base64.b64decode(b64_data)

    if getattr(args, "annotate", True):
        positions = _get_ref_positions(port, tab["id"])
        if positions:
            png_bytes = _annotate_image(png_bytes, positions)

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
        "annotated": getattr(args, "annotate", True),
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
            msg = f"saved {output_path} ({len(png_bytes)} bytes); too large to inline ({len(b64_out)}b64 > {max_b64}); read the file or use --no-annotate / a smaller viewport"
            if is_agent_mode(args):
                return emit_agent(msg)
            data["inlineSkipped"] = True
            return emit(
                make(
                    True,
                    "screenshot",
                    "screenshot captured (inline skipped: too large)",
                    data=data,
                    artifacts=[{"path": output_path, "kind": "screenshot", "bytes": len(png_bytes)}],
                ),
                compact=args.compact,
            )
        data["dataUri"] = f"data:image/png;base64,{b64_out}"
        if is_agent_mode(args):
            # emit the data URI on its own line so the harness can render/inspect it
            return emit_agent(f"saved {output_path} ({len(png_bytes)} bytes) url={tab.get('url')}\n{data['dataUri']}")
        return emit(
            make(
                True,
                "screenshot",
                "screenshot captured",
                data=data,
                artifacts=[{"path": output_path, "kind": "screenshot", "bytes": len(png_bytes)}],
            ),
            compact=args.compact,
        )

    if is_agent_mode(args):
        note = f" ({data['note']})" if data.get("note") else ""
        return emit_agent(f"saved {output_path} ({len(png_bytes)} bytes) url={tab.get('url')}{note}")
    return emit(
        make(
            True,
            "screenshot",
            "screenshot captured",
            data=data,
            artifacts=[{"path": output_path, "kind": "screenshot", "bytes": len(png_bytes)}],
        ),
        compact=args.compact,
    )
