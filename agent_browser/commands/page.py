from __future__ import annotations

import argparse
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agent_browser import cdp
from agent_browser.config import ARTIFACT_DIR, BRIDGE_PORT, MAX_OWNED_TABS
from agent_browser.envelope import emit, make
from agent_browser.process_fingerprint import session_owner_str
from agent_browser.state import append_event, events_since, write_refs
from agent_browser.target_lifecycle import prune_owned_tabs, resolve_target, target_ownership

TEXT_INLINE_LIMIT = 6000


def _prune_owned_tabs(port: int, *, max_owned: int = MAX_OWNED_TABS) -> dict[str, Any]:
    return prune_owned_tabs(port, max_owned=max_owned)


def _build_filter_opts(args: argparse.Namespace) -> dict | None:
    """Build a page_snapshot filter from the shared scan/diff filter flags. Returns
    None when no filter flag is set so page_snapshot uses its full default script."""
    interactive_only = getattr(args, "interactive_only", False)
    compact_ax = getattr(args, "compact_ax", False)
    depth = int(getattr(args, "depth", 0) or 0)
    selector = str(getattr(args, "selector", "") or "")
    include_urls = getattr(args, "include_urls", False)
    if not any([interactive_only, compact_ax, depth, selector, include_urls]):
        return None
    return {
        "interactive_only": interactive_only,
        "compact": compact_ax,
        "max_depth": depth,
        "selector": selector,
        "include_urls": include_urls,
    }


def select_tab(
    port: int, *, url: str | None = None, target_id: str | None = None, open_new: bool = False
) -> dict[str, Any]:
    if open_new and url:
        resolved = resolve_target(target=url, port=port, open_policy="new", owner=session_owner_str(), purpose="page")
        if not resolved.get("ok"):
            return resolved
        return {
            "ok": True,
            "tab": resolved.get("target"),
            "owned": True,
            "tabGc": resolved.get("tabGc"),
            "lease": resolved.get("lease"),
            "matched": resolved.get("matched"),
        }
    tabs = cdp.tabs(port)
    if target_id:
        ownership = target_ownership(target_id, session_owner_str(), port)
        if not ownership.get("ok"):
            return {"ok": False, "tab": None, **ownership}
        tab = next((t for t in tabs if t.get("id") == target_id), None)
        if tab:
            return {"ok": True, "tab": tab, "error": None, "lease": ownership.get("lease")}
        return {"ok": False, "tab": None, "error": "tab_no_match", "targetId": target_id}
    if url:
        resolved = resolve_target(
            target=url, port=port, open_policy="reuse-or-new", owner=session_owner_str(), purpose="page"
        )
        if not resolved.get("ok"):
            return resolved
        return {
            "ok": True,
            "tab": resolved.get("target"),
            "owned": True,
            "tabGc": resolved.get("tabGc"),
            "lease": resolved.get("lease"),
            "matched": resolved.get("matched"),
            "created": resolved.get("created"),
        }
    return _sticky_or_first(tabs, port=port)


def _sticky_or_first(tabs: list[dict[str, Any]], *, port: int = BRIDGE_PORT) -> dict[str, Any]:
    """Pick only a sticky/current tab leased to the current session."""
    page_tabs = [t for t in tabs if t.get("type") == "page"]
    try:
        from agent_browser.state import read_refs

        sticky_id = read_refs(port=port).get("targetId")
    except Exception:
        sticky_id = None
    if sticky_id:
        ownership = target_ownership(str(sticky_id), session_owner_str(), port)
        if not ownership.get("ok"):
            return {"ok": False, "tab": None, **ownership}
        sticky = next((t for t in page_tabs if t.get("id") == sticky_id), None)
        if sticky:
            return {"ok": True, "tab": sticky, "error": None, "lease": ownership.get("lease")}
    from agent_browser.target_lifecycle import current_session_lease

    lease = current_session_lease(port)
    if lease:
        tab = next((item for item in page_tabs if item.get("id") == lease.get("targetId")), None)
        if tab:
            return {"ok": True, "tab": tab, "error": None, "lease": lease}
    return {"ok": False, "tab": None, "error": "session_has_no_tab_lease"}


def wait_ready(port: int, target_id: str, *, timeout: float = 10.0, expected_url: str | None = None) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        result = cdp.eval_tab(
            port, target_id, "({url:location.href, readyState:document.readyState, title:document.title})", timeout=5
        )
        value = (
            result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
        )
        if isinstance(value, dict):
            last = value
            if (not expected_url or value.get("url") != "about:blank") and value.get("readyState") in {
                "interactive",
                "complete",
            }:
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
  const norm = (v) => String(v || '').trim().replace(/\s+/g, ' ');
  const meta = (...selectors) => {
    for (const sel of selectors) {
      const n = document.querySelector(sel);
      const v = n && (n.content || n.textContent || n.getAttribute('value') || '');
      if (norm(v)) return norm(v).slice(0, 800);
    }
    return '';
  };
  const selectorFor = (e) => {
    if (!e) return null;
    if (e.id) return '#' + CSS.escape(e.id);
    const cls = String(e.className || '').split(/\s+/).filter(Boolean).slice(0, 2).map(c => '.' + CSS.escape(c)).join('');
    return e.tagName.toLowerCase() + cls;
  };
  const articleScore = (e) => {
    const txt = (e.innerText || '').trim();
    if (!txt) return 0;
    let score = Math.min(txt.length, 50000);
    const tag = e.tagName.toLowerCase();
    if (tag === 'article') score += 1500;
    if (tag === 'main') score += 900;
    if (e.querySelector('h1,h2')) score += 300;
    if (e.querySelectorAll('p').length >= 3) score += 400;
    return score;
  };
  const visible = (e) => { const s=getComputedStyle(e), r=e.getBoundingClientRect(); return s.visibility!=='hidden' && s.display!=='none' && r.width>0 && r.height>0; };
  const nodes = Array.from(document.querySelectorAll('a[href],button,input,textarea,select,[role=button],[onclick],[tabindex]')).filter(visible).slice(0, 160);
  const refs = nodes.map((e,i) => ({ref:'@e'+(i+1), tag:e.tagName.toLowerCase(), text:(e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '').trim().replace(/\s+/g,' ').slice(0,160), href:e.href || null, name:e.name || null, type:e.type || null, id:e.id || null, className:String(e.className||'').slice(0,120), rect:(()=>{const r=e.getBoundingClientRect();return {x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}})() }));
  const links = Array.from(document.links || []).slice(0, 200).map(a => ({text:(a.innerText||'').trim().replace(/\s+/g,' ').slice(0,160), href:a.href}));
  const images = Array.from(document.images || []).slice(0, 120).map(img => ({alt:img.alt||'', src:img.currentSrc || img.src}));
  const text = (document.body?.innerText || '').trim().replace(/\n{3,}/g,'\n\n');
  const articleNodes = Array.from(document.querySelectorAll('article,main,[role=main],.article,.post,.entry,.content,#content'));
  const bestArticle = articleNodes.map(e => ({e, score: articleScore(e)})).sort((a,b) => b.score-a.score)[0];
  const articleText = (bestArticle && bestArticle.score > 200 ? bestArticle.e.innerText : text).trim().replace(/\n{3,}/g,'\n\n');
  const articleTitle = norm(document.querySelector('h1')?.innerText) || meta('meta[property="og:title"]','meta[name="twitter:title"]') || document.title;
  const articleCandidate = {
    title: articleTitle,
    byline: meta('meta[name="author"]','meta[property="article:author"]','[rel="author"]','.author','.byline'),
    siteName: meta('meta[property="og:site_name"]'),
    excerpt: meta('meta[property="og:description"]','meta[name="description"]','meta[name="twitter:description"]'),
    lang: document.documentElement.lang || '',
    dir: document.documentElement.dir || '',
    source: bestArticle && bestArticle.score > 200 ? 'semantic-dom' : 'body-fallback',
    selector: bestArticle && bestArticle.score > 200 ? selectorFor(bestArticle.e) : 'body',
    fallback: !(bestArticle && bestArticle.score > 200),
    textContent: articleText,
    length: articleText.length
  };
  const hydration = ['__NEXT_DATA__','__NUXT__','__APP_DATA__','__INITIAL_STATE__'].filter(k => window[k]);
  const scripts = Array.from(document.scripts || []).map(s => s.src || s.textContent || '').join('\n').slice(0, 80000);
  const endpoints = Array.from(new Set((scripts.match(/https?:\/\/[^"'`\\\s)]+|\/[A-Za-z0-9_./-]*(?:api|graphql|playurl|token)[A-Za-z0-9_./?=&%-]*/gi)||[]))).slice(0,80);
  return {url: location.href, title: document.title, readyState: document.readyState, text, links, images, refs, articleCandidate, hydrationKeys: hydration, endpointHints: endpoints, counts:{links:links.length, images:images.length, refs:refs.length, textLength:text.length, articleLength:articleCandidate.length, endpointHints:endpoints.length}};
})()
"""


def page_snapshot(
    port: int,
    target_id: str,
    *,
    mode: str = "all",
    limit: int = 30,
    offset: int = 0,
    filter_opts: dict | None = None,
    write_state: bool = True,
) -> dict[str, Any]:
    if filter_opts and any(filter_opts.values()):
        from agent_browser.commands.snapshot_filter import build_filter_script

        script = build_filter_script(**filter_opts)
    else:
        script = _snapshot_script()
    result = cdp.eval_tab(port, target_id, script, timeout=10)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    if not isinstance(value, dict):
        return {"ok": False, "error": result.get("error") or "snapshot_failed", "raw": result}
    readability = None
    if mode == "article":
        from agent_browser.readability import extract_readability_article
        readability = extract_readability_article(port, target_id)
        if readability.get("ok") and isinstance(readability.get("article"), dict):
            value["articleCandidate"] = readability["article"]
        else:
            value["readability"] = {"ok": False, "error": readability.get("error")}
    text = str(value.get("text") or "")
    artifacts: list[dict[str, Any]] = []
    if len(text) > TEXT_INLINE_LIMIT:
        path = _artifact_path(target_id, "text.txt")
        path.write_text(text, encoding="utf-8")
        value["text"] = text[offset : offset + TEXT_INLINE_LIMIT]
        value["truncated"] = True
        value["full_text_artifact"] = str(path)
        value["textOffset"] = offset
        value["textLimit"] = TEXT_INLINE_LIMIT
        artifacts.append({"path": str(path), "kind": "full_text", "bytes": path.stat().st_size})
    else:
        value["truncated"] = False
    candidate = value.get("articleCandidate")
    if isinstance(candidate, dict):
        article_text = str(candidate.get("textContent") or "")
        article_html = str(candidate.get("content") or "")
        if article_html:
            path = _artifact_path(target_id, "article.html")
            path.write_text(article_html, encoding="utf-8")
            candidate["content"] = ""
            candidate["content_artifact"] = str(path)
            artifacts.append({"path": str(path), "kind": "article_html", "bytes": path.stat().st_size})
        if len(article_text) > TEXT_INLINE_LIMIT:
            path = _artifact_path(target_id, "article.txt")
            path.write_text(article_text, encoding="utf-8")
            candidate["textContent"] = article_text[offset : offset + TEXT_INLINE_LIMIT]
            candidate["truncated"] = True
            candidate["full_text_artifact"] = str(path)
            candidate["textOffset"] = offset
            candidate["textLimit"] = TEXT_INLINE_LIMIT
            artifacts.append({"path": str(path), "kind": "article_text", "bytes": path.stat().st_size})
        else:
            candidate["truncated"] = False
    if mode in {"refs", "ax-tree"}:
        value = {k: value[k] for k in ("url", "title", "readyState", "refs", "counts") if k in value}
    elif mode == "links":
        value = {k: value[k] for k in ("url", "title", "readyState", "links", "counts") if k in value}
    elif mode == "text":
        value = {
            k: value[k]
            for k in (
                "url",
                "title",
                "readyState",
                "text",
                "counts",
                "truncated",
                "full_text_artifact",
                "textOffset",
                "textLimit",
            )
            if k in value
        }
    elif mode == "article":
        article = _article(value)
        value = {
            "url": value.get("url"),
            "title": article.get("title") or value.get("title"),
            "article": article,
            "counts": value.get("counts"),
            "truncated": value.get("truncated"),
            "full_text_artifact": value.get("full_text_artifact"),
            "readability": {
                "ok": bool(readability and readability.get("ok")),
                "error": (readability or {}).get("error") if readability else None,
            },
        }
    if "refs" in value:
        value["refs"] = value.get("refs", [])[:limit]
        # write_state=False lets callers (e.g. `do`'s before/after dom_signature)
        # take a throwaway snapshot WITHOUT clobbering the sticky refs state, which
        # holds simphtml refs that carry cssSelector for element targeting.
        if write_state:
            write_refs(
                {
                    "targetId": target_id,
                    "url": value.get("url"),
                    "refs": value.get("refs", []),
                    "generated_at": time.time(),
                },
                port=port,
            )
    seq = append_event("observe", {"targetId": target_id, "url": value.get("url"), "mode": mode})
    return {"ok": True, "snapshot": value, "artifacts": artifacts, "seq": seq}


def _article(snapshot: dict[str, Any]) -> dict[str, Any]:
    candidate = snapshot.get("articleCandidate")
    if isinstance(candidate, dict) and str(candidate.get("textContent") or "").strip():
        return {
            "title": candidate.get("title") or snapshot.get("title"),
            "byline": candidate.get("byline") or "",
            "siteName": candidate.get("siteName") or "",
            "excerpt": candidate.get("excerpt") or "",
            "lang": candidate.get("lang") or "",
            "dir": candidate.get("dir") or "",
            "source": candidate.get("source") or "semantic-dom",
            "selector": candidate.get("selector"),
            "fallback": bool(candidate.get("fallback")),
            "confidence": float(candidate.get("confidence") or (0.6 if not candidate.get("fallback") else 0.35)),
            "textContent": candidate.get("textContent") or "",
            "content_artifact": candidate.get("content_artifact"),
            "length": int(candidate.get("length") or len(str(candidate.get("textContent") or ""))),
            "truncated": bool(candidate.get("truncated")),
            "full_text_artifact": candidate.get("full_text_artifact"),
            "textOffset": candidate.get("textOffset"),
            "textLimit": candidate.get("textLimit"),
        }
    text = str(snapshot.get("text") or "")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return {
        "title": snapshot.get("title"),
        "byline": "",
        "siteName": "",
        "excerpt": "",
        "source": "body-fallback",
        "selector": "body",
        "fallback": True,
        "confidence": 0.25,
        "textContent": "\n".join(lines),
        "content": "",
        "length": len(text),
        "truncated": bool(snapshot.get("truncated")),
        "full_text_artifact": snapshot.get("full_text_artifact"),
    }


def extract_from_snapshot(snapshot: dict[str, Any], mode: str) -> dict[str, Any]:
    if mode == "text":
        return {
            "text": snapshot.get("text", ""),
            "truncated": snapshot.get("truncated"),
            "full_text_artifact": snapshot.get("full_text_artifact"),
        }
    if mode == "links":
        return {"links": snapshot.get("links", [])}
    if mode == "images":
        return {"images": snapshot.get("images", [])}
    if mode == "article":
        if isinstance(snapshot.get("article"), dict):
            return {"article": snapshot.get("article")}
        return {"article": _article(snapshot)}
    if mode == "json":
        return {"page": snapshot}
    if mode == "tables":
        return {"tables": [], "note": "table extraction has no table-specific records in compact snapshot"}
    if mode == "adapter":
        return {
            "records": [],
            "diagnostic": {
                "url": snapshot.get("url"),
                "title": snapshot.get("title"),
                "goal": "adapter promotion requires site-specific extractor",
            },
        }
    return {"page": snapshot}


def spa_degrade_hint(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    counts = snapshot.get("counts") if isinstance(snapshot.get("counts"), dict) else {}
    if int(counts.get("textLength") or len(str(snapshot.get("text") or ""))) >= 500:
        return None
    if snapshot.get("hydrationKeys"):
        return {"degraded": True, "data_source": "hydration", "keys": snapshot.get("hydrationKeys")}
    endpoints = snapshot.get("endpointHints") or []
    if endpoints:
        return {
            "degraded": True,
            "data_source": "api",
            "endpoint": endpoints[0],
            "next_command": "agent-browser-cli fetch " + quote(str(endpoints[0]), safe=":/?&=%") + " ",
        }
    return None


def dom_signature(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        return {}
    return {
        "url": snapshot.get("url"),
        "title": snapshot.get("title"),
        "refs": len(snapshot.get("refs") or []),
        "links": len(snapshot.get("links") or []),
        "textLength": (
            (snapshot.get("counts") or {}).get("textLength")
            if isinstance(snapshot.get("counts"), dict)
            else len(str(snapshot.get("text") or ""))
        ),
    }


def cmd_scan(args: argparse.Namespace) -> int:
    """Low-level page snapshot for the `scan-page`/`scan` and `task open-observe`
    debug paths. Selects (or opens) a tab, optionally waits for the expected URL,
    then returns a page_snapshot envelope. Agents use the `look` facade instead."""
    phase = getattr(args, "command", "scan-page")
    port = getattr(args, "port", BRIDGE_PORT)
    selected = select_tab(
        port,
        url=getattr(args, "url", None),
        target_id=getattr(args, "target_id", None),
        open_new=bool(getattr(args, "open_new", False)),
    )
    if not selected.get("ok"):
        return emit(
            make(
                False,
                phase,
                "tab not found",
                data=selected,
                failure={
                    "error_class": "tab_no_match",
                    "symptoms": [selected.get("error", "")],
                    "recovery": {"command": "agent-browser-cli go <url> "},
                },
            ),
            compact=args.compact,
        )
    tab = selected["tab"]
    if getattr(args, "url", None):
        wait_ready(
            port,
            tab["id"],
            timeout=min(float(getattr(args, "timeout", 10.0)), 20.0),
            expected_url=getattr(args, "url", None),
        )
    since = int(getattr(args, "since", 0) or 0)
    if since:
        ev = events_since(since)
        return emit(
            make(
                True,
                phase,
                "events listed since seq",
                data={"since": since, "count": len(ev), "events": ev[: int(getattr(args, "limit", 30) or 30)]},
            ),
            compact=args.compact,
        )
    snapshot = page_snapshot(
        port,
        tab["id"],
        mode=getattr(args, "mode", "all"),
        limit=getattr(args, "limit", 30),
        offset=getattr(args, "offset", 0),
        filter_opts=_build_filter_opts(args),
    )
    ok = bool(snapshot.get("ok"))
    snap = snapshot.get("snapshot") or {}
    degrade = spa_degrade_hint(snap) if ok else None
    data = {
        "targetId": tab.get("id"),
        "owned": selected.get("owned", False),
        "matched": selected.get("matched"),
        "snapshot": snap,
        "degraded": bool(degrade),
        "degrade": degrade,
        "seq": snapshot.get("seq"),
        "raw": None if ok else snapshot,
    }
    next_command = (degrade or {}).get("next_command") or (
        "agent-browser-cli scan-page --mode refs " if ok and getattr(args, "mode", "all") != "refs" else None
    )
    return emit(
        make(
            ok,
            phase,
            "page observed" if ok else "scan failed",
            data=data,
            artifacts=snapshot.get("artifacts") or [],
            next_command=next_command,
            failure=None
            if ok
            else {
                "error_class": "scan_failed",
                "symptoms": [snapshot.get("error", "")],
                "recovery": {"command": "agent-browser-cli bridge-up "},
            },
        ),
        compact=args.compact,
    )
