from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agent_browser import cdp
from agent_browser.config import ARTIFACT_DIR, BRIDGE_PORT, MAX_OWNED_TABS
from agent_browser.state import add_owned_tabs, append_event, events_since, read_owned_tabs, read_refs, write_owned_tabs, write_refs

TEXT_INLINE_LIMIT = 6000


def _prune_owned_tabs(port: int, *, max_owned: int = MAX_OWNED_TABS) -> dict[str, Any]:
    tabs = cdp.tabs(port)
    live = {str(t.get("id") or "") for t in tabs if t.get("id")}
    owned = [tid for tid in read_owned_tabs() if tid in live]
    closed: list[str] = []
    overflow = max(len(owned) - max_owned, 0)
    for tid in owned[:overflow]:
        if cdp.close_tab(port, tid):
            closed.append(tid)
    if overflow or len(owned) != len(read_owned_tabs()):
        write_owned_tabs([tid for tid in owned if tid not in closed])
    return {"owned": len(owned), "closed": closed, "maxOwnedTabs": max_owned}


def select_tab(port: int, *, url: str | None = None, target_id: str | None = None, open_new: bool = False) -> dict[str, Any]:
    if open_new and url:
        gc = _prune_owned_tabs(port)
        created = cdp.new_tab(port, url)
        if not created.get("ok"):
            return created
        tab = created.get("tab", {})
        tid = tab.get("id")
        if tid:
            add_owned_tabs([tid]); append_event("tab.open", {"targetId": tid, "url": url})
        return {"ok": True, "tab": tab, "owned": bool(tid), "tabGc": gc}
    tabs = cdp.tabs(port)
    if target_id:
        tab = next((t for t in tabs if t.get("id") == target_id), None)
        return {"ok": bool(tab), "tab": tab, "error": None if tab else "tab_no_match"}
    if url:
        tab = next((t for t in tabs if url in (t.get("url") or "")), None)
        if tab:
            return {"ok": True, "tab": tab, "matched": "existing"}
        return select_tab(port, url=url, open_new=True)
    page_tabs = [t for t in tabs if t.get("type") == "page"]
    tab = page_tabs[0] if page_tabs else None
    return {"ok": bool(tab), "tab": tab, "error": None if tab else "tab_no_match"}


def wait_ready(port: int, target_id: str, *, timeout: float = 10.0, expected_url: str | None = None) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        result = cdp.eval_tab(port, target_id, "({url:location.href, readyState:document.readyState, title:document.title})", timeout=5)
        value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
        if isinstance(value, dict):
            last = value
            if (not expected_url or value.get("url") != "about:blank") and value.get("readyState") in {"interactive", "complete"}:
                return {"ok": True, "state": value}
        time.sleep(0.3)
    return {"ok": False, "state": last}


def _artifact_path(target_id: str, suffix: str) -> Path:
    root = ARTIFACT_DIR / "page" / time.strftime("%Y%m%d-%H%M%S")
    root.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", target_id or "tab")[:60]
    return root / f"{safe}-{suffix}"


def _snapshot_script() -> str:
    return r"""
(() => {
  const visible = (e) => { const s=getComputedStyle(e), r=e.getBoundingClientRect(); return s.visibility!=='hidden' && s.display!=='none' && r.width>0 && r.height>0; };
  const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick],[tabindex]')).filter(visible).slice(0, 160);
  const refs = nodes.map((e,i) => ({ref:'@e'+(i+1), tag:e.tagName.toLowerCase(), text:(e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '').trim().replace(/\s+/g,' ').slice(0,160), href:e.href || null, name:e.name || null, type:e.type || null, id:e.id || null, className:String(e.className||'').slice(0,120), rect:(()=>{const r=e.getBoundingClientRect();return {x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}})() }));
  const links = Array.from(document.links || []).slice(0, 200).map(a => ({text:(a.innerText||'').trim().replace(/\s+/g,' ').slice(0,160), href:a.href}));
  const images = Array.from(document.images || []).slice(0, 120).map(img => ({alt:img.alt||'', src:img.currentSrc || img.src}));
  const text = (document.body?.innerText || '').trim().replace(/\n{3,}/g,'\n\n');
  const hydration = ['__NEXT_DATA__','__NUXT__','__APP_DATA__','__INITIAL_STATE__'].filter(k => window[k]);
  const scripts = Array.from(document.scripts || []).map(s => s.src || s.textContent || '').join('\n').slice(0, 80000);
  const endpoints = Array.from(new Set((scripts.match(/https?:\/\/[^"'`\\\s)]+|\/[A-Za-z0-9_./-]*(?:api|graphql|playurl|token)[A-Za-z0-9_./?=&%-]*/gi)||[]))).slice(0,80);
  return {url: location.href, title: document.title, readyState: document.readyState, text, links, images, refs, hydrationKeys: hydration, endpointHints: endpoints, counts:{links:links.length, images:images.length, refs:refs.length, textLength:text.length, endpointHints:endpoints.length}};
})()
"""


def page_snapshot(port: int, target_id: str, *, mode: str = "all", limit: int = 30, offset: int = 0) -> dict[str, Any]:
    result = cdp.eval_tab(port, target_id, _snapshot_script(), timeout=10)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    if not isinstance(value, dict):
        return {"ok": False, "error": result.get("error") or "snapshot_failed", "raw": result}
    text = str(value.get("text") or "")
    artifacts: list[dict[str, Any]] = []
    if len(text) > TEXT_INLINE_LIMIT:
        path = _artifact_path(target_id, "text.txt")
        path.write_text(text, encoding="utf-8")
        value["text"] = text[offset: offset + TEXT_INLINE_LIMIT]
        value["truncated"] = True
        value["full_text_artifact"] = str(path)
        value["textOffset"] = offset
        value["textLimit"] = TEXT_INLINE_LIMIT
        artifacts.append({"path": str(path), "kind": "full_text", "bytes": path.stat().st_size})
    else:
        value["truncated"] = False
    if mode in {"refs", "ax-tree"}:
        value = {k: value[k] for k in ("url", "title", "readyState", "refs", "counts") if k in value}
    elif mode == "links":
        value = {k: value[k] for k in ("url", "title", "readyState", "links", "counts") if k in value}
    elif mode == "text":
        value = {k: value[k] for k in ("url", "title", "readyState", "text", "counts", "truncated", "full_text_artifact", "textOffset", "textLimit") if k in value}
    elif mode == "article":
        article = _article(value)
        value = {"url": value.get("url"), "title": article.get("title") or value.get("title"), "article": article, "counts": value.get("counts"), "truncated": value.get("truncated"), "full_text_artifact": value.get("full_text_artifact")}
    if "refs" in value:
        value["refs"] = value.get("refs", [])[:limit]
        write_refs({"targetId": target_id, "url": value.get("url"), "refs": value.get("refs", []), "generated_at": time.time()})
    seq = append_event("observe", {"targetId": target_id, "url": value.get("url"), "mode": mode})
    return {"ok": True, "snapshot": value, "artifacts": artifacts, "seq": seq}


def _article(snapshot: dict[str, Any]) -> dict[str, Any]:
    text = str(snapshot.get("text") or "")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return {"title": snapshot.get("title"), "byline": "", "textContent": "\n".join(lines), "length": len(text)}


def extract_from_snapshot(snapshot: dict[str, Any], mode: str) -> dict[str, Any]:
    if mode == "text": return {"text": snapshot.get("text", ""), "truncated": snapshot.get("truncated"), "full_text_artifact": snapshot.get("full_text_artifact")}
    if mode == "links": return {"links": snapshot.get("links", [])}
    if mode == "images": return {"images": snapshot.get("images", [])}
    if mode == "json": return {"page": snapshot}
    if mode == "tables": return {"tables": [], "note": "table extraction has no table-specific records in compact snapshot"}
    if mode == "adapter": return {"records": [], "diagnostic": {"url": snapshot.get("url"), "title": snapshot.get("title"), "goal": "adapter promotion requires site-specific extractor"}}
    return {"page": snapshot}


def spa_degrade_hint(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    counts = snapshot.get("counts") if isinstance(snapshot.get("counts"), dict) else {}
    if int(counts.get("textLength") or len(str(snapshot.get("text") or ""))) >= 500:
        return None
    if snapshot.get("hydrationKeys"):
        return {"degraded": True, "data_source": "hydration", "keys": snapshot.get("hydrationKeys")}
    endpoints = snapshot.get("endpointHints") or []
    if endpoints:
        return {"degraded": True, "data_source": "api", "endpoint": endpoints[0], "next_command": "agent-browser-cli page-fetch " + quote(str(endpoints[0]), safe=':/?&=%') + " --compact"}
    return None


def dom_signature(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(snapshot, dict): return {}
    return {"url": snapshot.get("url"), "title": snapshot.get("title"), "refs": len(snapshot.get("refs") or []), "links": len(snapshot.get("links") or []), "textLength": ((snapshot.get("counts") or {}).get("textLength") if isinstance(snapshot.get("counts"), dict) else len(str(snapshot.get("text") or "")))}
