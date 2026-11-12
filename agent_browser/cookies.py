from __future__ import annotations

from typing import Any
from urllib.parse import urlparse


from . import live
from .config import LIVE_PORT


def _domain_from_url(url: str) -> str:
    return urlparse(url).hostname or ""


def _normalize_cookie_domain(domain: str | None) -> str:
    raw = (domain or "").strip()
    if "://" in raw:
        raw = urlparse(raw).hostname or raw
    return raw.lstrip(".").lower()


def _domain_related(host: str, domain: str) -> bool:
    host = host.lstrip(".").lower()
    domain = domain.lstrip(".").lower()
    if not host or not domain:
        return False
    return host == domain or host.endswith(f".{domain}") or domain.endswith(f".{host}")


def _candidate_cookie_urls(domain: str | None, sessions: list[dict[str, Any]]) -> list[str]:
    urls: list[str] = []
    needle = _normalize_cookie_domain(domain)
    if needle:
        urls.extend([f"https://{needle}/", f"http://{needle}/"])
        parts = needle.split(".")
        if len(parts) > 2:
            parent = ".".join(parts[1:])
            urls.extend([f"https://{parent}/", f"http://{parent}/"])
    for sess in sessions:
        url = str(sess.get("url") or "")
        if not url.startswith(("http://", "https://")):
            continue
        host = _domain_from_url(url)
        if needle and not _domain_related(host, needle):
            continue
        urls.append(url)
    out: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def live_cookie_rows(
    domain: str | None, *, port: int = LIVE_PORT, limit: int = 300, include_values: bool = True, max_attempts: int = 8
) -> dict[str, Any]:
    sessions = live.live_sessions(port)
    if not sessions.get("ok"):
        return {"ok": False, "error": "live_bridge_unavailable", "details": sessions}
    session_list = [s for s in sessions.get("sessions", []) if isinstance(s, dict)]
    if not session_list:
        return {
            "ok": True,
            "domain": domain,
            "source": f"live-extension:{port}",
            "count": 0,
            "cookies": [],
            "valuesIncluded": include_values,
            "masterKeyAvailable": None,
            "attempts": [],
            "sessionCount": 0,
        }
    needle = _normalize_cookie_domain(domain)
    # Prefer a session from the user's main Chrome (label=user) over the
    # managed Chrome (label=managed). The user's browser has the real login
    # cookies; managed Chrome typically doesn't.
    user_sessions = [s for s in session_list if str(s.get("label") or "") == "user"]
    executor_pool = user_sessions if user_sessions else session_list
    executor = next(
        (s for s in executor_pool if needle and _domain_related(_domain_from_url(str(s.get("url") or "")), needle)),
        executor_pool[0],
    )
    executor_id = str(executor.get("id"))
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    attempts: list[dict[str, Any]] = []
    for url in _candidate_cookie_urls(domain, session_list)[:max_attempts]:
        host = _domain_from_url(url)
        result = live.live_execute(port, {"cmd": "cookies", "url": url}, session_id=executor_id, timeout=10)
        data = (result.get("result") or {}).get("data") if result.get("ok") else None
        attempt = {
            "url": url,
            "ok": bool(result.get("ok")) and isinstance(data, list),
            "count": len(data) if isinstance(data, list) else 0,
        }
        if not attempt["ok"]:
            attempt["error"] = result.get("error") or result.get("result")
        attempts.append(attempt)
        if not isinstance(data, list):
            continue
        for cookie in data:
            cookie_domain = str(cookie.get("domain") or host)
            if needle and not _domain_related(cookie_domain, needle):
                continue
            key = (cookie_domain, cookie.get("name") or "", cookie.get("path") or "/")
            if key in seen:
                continue
            seen.add(key)
            item = {
                "host_key": cookie_domain,
                "name": cookie.get("name") or "",
                "path": cookie.get("path") or "/",
                "expires_utc": 0,
                "secure": bool(cookie.get("secure")),
                "httpOnly": bool(cookie.get("httpOnly")),
                "sameSite": cookie.get("sameSite"),
                "value_present": bool(cookie.get("value")),
                "decrypted": include_values,
                "source_url": url,
            }
            if include_values:
                item["value"] = cookie.get("value", "")
            rows.append(item)
            if len(rows) >= limit:
                break
        if len(rows) >= limit:
            break
    return {
        "ok": True,
        "domain": domain,
        "source": f"live-extension:{port}",
        "count": len(rows),
        "cookies": rows,
        "valuesIncluded": include_values,
        "masterKeyAvailable": None,
        "attempts": attempts,
        "sessionCount": len(session_list),
    }
