"""Snapshot filtering: --interactive-only, --compact-ax, --depth, --selector, --include-urls."""

from __future__ import annotations

from typing import Any


def build_filter_script(
    *,
    interactive_only: bool = False,
    compact: bool = False,
    max_depth: int = 0,
    selector: str = "",
    include_urls: bool = False,
) -> str:
    opts = {
        "interactiveOnly": interactive_only,
        "compact": compact,
        "maxDepth": max_depth,
        "selector": selector,
        "includeUrls": include_urls,
    }
    import json

    opts_json = json.dumps(opts)
    return rf"""
(() => {{
  const opts = {opts_json};
  const norm = (v) => String(v || '').trim().replace(/\s+/g, ' ');
  const visible = (e) => {{
    const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity) > 0 && r.width > 0 && r.height > 0;
  }};
  const isInteractive = (e) => {{
    const tag = e.tagName.toLowerCase();
    if (['a','button','input','textarea','select'].includes(tag)) return true;
    if (e.getAttribute('role') === 'button') return true;
    if (e.getAttribute('onclick')) return true;
    if (e.getAttribute('tabindex') && e.getAttribute('tabindex') !== '-1') return true;
    return false;
  }};
  const depthOf = (e, root) => {{
    let d = 0, cur = e;
    while (cur && cur !== root) {{ d++; cur = cur.parentElement; }}
    return d;
  }};

  let root = document.body;
  if (opts.selector) {{
    const sel = document.querySelector(opts.selector);
    if (sel) root = sel;
  }}

  let candidates = Array.from(root.querySelectorAll('a[href],button,input,textarea,select,[role=button],[role=link],[role=menuitem],[role=tab],[role=checkbox],[role=radio],[onclick],[tabindex]')).filter(visible);
  if (opts.maxDepth > 0) {{
    candidates = candidates.filter(e => depthOf(e, root) <= opts.maxDepth);
  }}
  candidates = candidates.slice(0, 160);

  const refs = candidates.map((e, i) => {{
    const base = {{
      ref: '@e' + (i + 1),
      tag: e.tagName.toLowerCase(),
      text: norm(e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '').slice(0, 160),
    }};
    if (opts.compact) {{
      base.role = e.getAttribute('role') || '';
      base.name = e.getAttribute('aria-label') || e.name || '';
      if (opts.includeUrls && e.href) base.href = e.href;
      return base;
    }}
    base.href = opts.includeUrls ? (e.href || null) : null;
    base.name = e.name || null;
    base.type = e.type || null;
    base.id = e.id || null;
    base.className = String(e.className || '').slice(0, 120);
    base.rect = (() => {{ const r = e.getBoundingClientRect(); return {{x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}}; }})();
    if (opts.includeUrls && e.href) base.href = e.href;
    return base;
  }});

  let text = '';
  let links = [];
  let images = [];
  if (!opts.interactiveOnly) {{
    text = (root.innerText || '').trim().replace(/\n{{3,}}/g, '\\n\\n');
    links = Array.from(root.querySelectorAll('a[href]')).filter(visible).slice(0, 200).map(a => ({{
      text: norm(a.innerText).slice(0, 160),
      href: a.href
    }}));
    images = Array.from(root.querySelectorAll('img')).filter(visible).slice(0, 120).map(img => ({{
      alt: img.alt || '',
      src: img.currentSrc || img.src
    }}));
  }}

  return {{
    url: location.href,
    title: document.title,
    readyState: document.readyState,
    filtered: true,
    filterOpts: opts,
    scopeSelector: opts.selector || 'body',
    text,
    links,
    images,
    refs,
    counts: {{
      refs: refs.length,
      links: links.length,
      images: images.length,
      textLength: text.length,
    }},
  }};
}})()
"""


PLACEHOLDER_FILTER_APPLY = True  # marker for append


def apply_filter_to_snapshot(snapshot: dict[str, Any], *, mode: str, limit: int = 30) -> dict[str, Any]:
    if mode in {"refs", "ax-tree"}:
        return {
            k: snapshot[k]
            for k in ("url", "title", "readyState", "refs", "counts", "filtered", "filterOpts", "scopeSelector")
            if k in snapshot
        }
    if mode == "links":
        return {k: snapshot[k] for k in ("url", "title", "readyState", "links", "counts", "filtered") if k in snapshot}
    if mode == "text":
        return {
            k: snapshot[k]
            for k in ("url", "title", "readyState", "text", "counts", "filtered", "truncated", "full_text_artifact")
            if k in snapshot
        }
    return snapshot


def has_filter_args(args: object) -> bool:
    return bool(
        getattr(args, "interactive_only", False)
        or getattr(args, "compact_ax", False)
        or getattr(args, "depth", 0)
        or getattr(args, "selector", "")
        or getattr(args, "include_urls", False)
    )
