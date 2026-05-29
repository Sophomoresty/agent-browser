from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from agent_browser import cdp

READABILITY_JS = Path(__file__).resolve().parent / "vendor" / "readability" / "Readability.js"


@lru_cache(maxsize=1)
def readability_source() -> str:
    return READABILITY_JS.read_text(encoding="utf-8")


def _article_confidence(article: dict[str, Any]) -> float:
    length = int(article.get("length") or len(str(article.get("textContent") or "")))
    title = bool(str(article.get("title") or "").strip())
    excerpt = bool(str(article.get("excerpt") or "").strip())
    if length >= 1200 and title:
        return 0.95
    if length >= 500 and title:
        return 0.88 if excerpt else 0.82
    if length >= 180:
        return 0.68
    return 0.45


def _readability_eval_script() -> str:
    source = readability_source()
    return f"""
(() => {{
  try {{
    {source}
    const ReadabilityCtor = (typeof Readability !== 'undefined' && Readability) || (typeof ReadabilityModule !== 'undefined' && ReadabilityModule);
    if (!ReadabilityCtor) return {{ok:false, error:'readability_constructor_missing'}};
    const doc = document.cloneNode(true);
    const parsed = new ReadabilityCtor(doc, {{
      charThreshold: 120,
      keepClasses: false,
      nbTopCandidates: 5,
    }}).parse();
    if (!parsed || !String(parsed.textContent || '').trim()) {{
      return {{ok:false, error:'readability_empty'}};
    }}
    const meta = (sel) => {{
      const n = document.querySelector(sel);
      return n ? String(n.content || n.textContent || '').trim() : '';
    }};
    return {{
      ok: true,
      article: {{
        title: parsed.title || document.title || '',
        byline: parsed.byline || meta('meta[name="author"]') || '',
        siteName: parsed.siteName || meta('meta[property="og:site_name"]') || '',
        excerpt: parsed.excerpt || meta('meta[name="description"]') || meta('meta[property="og:description"]') || '',
        lang: parsed.lang || document.documentElement.lang || '',
        dir: parsed.dir || document.documentElement.dir || '',
        source: 'readability-js',
        selector: 'Readability.parse()',
        fallback: false,
        content: parsed.content || '',
        textContent: parsed.textContent || '',
        length: parsed.length || String(parsed.textContent || '').length,
        publishedTime: parsed.publishedTime || '',
      }},
    }};
  }} catch (e) {{
    return {{ok:false, error: String((e && e.stack) || e)}};
  }}
}})()
"""


def extract_readability_article(port: int, target_id: str, *, timeout: float = 10.0) -> dict[str, Any]:
    if not READABILITY_JS.exists():
        return {"ok": False, "error": "readability_asset_missing", "path": str(READABILITY_JS)}
    result = cdp.eval_tab(port, target_id, _readability_eval_script(), timeout=timeout)
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    if not isinstance(value, dict) or not value.get("ok"):
        return {
            "ok": False,
            "error": (value or {}).get("error")
            if isinstance(value, dict)
            else result.get("error", "readability_eval_failed"),
            "raw": result if not isinstance(value, dict) else None,
        }
    article = value.get("article") if isinstance(value.get("article"), dict) else {}
    article["confidence"] = _article_confidence(article)
    article["contentBytes"] = len(str(article.get("content") or "").encode("utf-8"))
    return {"ok": True, "article": article}


def readability_asset_info() -> dict[str, Any]:
    return {
        "path": str(READABILITY_JS),
        "exists": READABILITY_JS.exists(),
        "bytes": READABILITY_JS.stat().st_size if READABILITY_JS.exists() else 0,
        "source": "@mozilla/readability",
        "version": "0.6.0",
    }
