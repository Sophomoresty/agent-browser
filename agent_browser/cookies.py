from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import cdp, live
from .config import HOME, IS_DARWIN, LIVE_PORT, USER_CHROME_COOKIES, USER_CHROME_PROFILE, WINDOWS_HOME
from .windows_ps import run_pwsh

CHROME_EPOCH_DELTA = 11644473600


def _domain_clause(domain: str | None) -> tuple[str, tuple[Any, ...]]:
    if not domain:
        return "", ()
    return " WHERE host_key LIKE ?", (f"%{domain.lstrip('.')}%",)


def _chrome_user_data_dir() -> Path:
    if IS_DARWIN:
        return HOME / "Library/Application Support/Google/Chrome"
    return WINDOWS_HOME / "AppData/Local/Google/Chrome/User Data"


def _fallback_cookie_paths(primary: Path, *, all_profiles: bool = False) -> list[Path]:
    paths = [primary]
    if not all_profiles:
        return paths
    user_data = _chrome_user_data_dir()
    try:
        entries = sorted(user_data.iterdir()) if user_data.is_dir() else []
    except OSError:
        return paths
    profiles = [p.name for p in entries if p.is_dir() and (p.name == "Default" or p.name.startswith("Profile "))]
    for profile in profiles:
        p = user_data / profile / ("Cookies" if IS_DARWIN else "Network/Cookies")
        if p not in paths:
            paths.append(p)
    return paths


def _copy_readable(paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for cookie_path in paths:
        item: dict[str, Any] = {"path": str(cookie_path), "exists": cookie_path.exists(), "ok": False}
        if not cookie_path.exists():
            rows.append(item)
            continue
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            shutil.copy2(cookie_path, tmp_path)
            item.update({"ok": True, "tmp": tmp_path})
        except Exception as exc:
            item["error"] = str(exc)
            tmp_path.unlink(missing_ok=True)
        rows.append(item)
    return rows


def _profile_name_for_cookie_path(path: Path) -> str:
    try:
        return path.parents[1].name
    except Exception:
        return ""


def get_chrome_master_key() -> bytes | None:
    local_state = WINDOWS_HOME / "AppData/Local/Google/Chrome/User Data/Local State"
    try:
        state = json.loads(local_state.read_text(encoding="utf-8"))
        encrypted = base64.b64decode(state["os_crypt"]["encrypted_key"])
        if encrypted.startswith(b"DPAPI"):
            encrypted = encrypted[5:]
        b64 = base64.b64encode(encrypted).decode()
        ps = (
            "Add-Type -AssemblyName System.Security; "
            + f"$b=[Convert]::FromBase64String('{b64}'); "
            + "$p=[System.Security.Cryptography.ProtectedData]::Unprotect($b,$null,[System.Security.Cryptography.DataProtectionScope]::CurrentUser); [Convert]::ToBase64String($p)"
        )
        wrapper = run_pwsh(ps, timeout=20)
        if wrapper.get("ok") and wrapper.get("returncode") == 0:
            return base64.b64decode(wrapper.get("stdout", "").strip())
    except Exception:
        return None
    return None


def decrypt_cookie_value(encrypted: bytes, fallback_value: bytes | str | None, master_key: bytes | None) -> str | None:
    if fallback_value:
        return fallback_value.decode() if isinstance(fallback_value, bytes) else str(fallback_value)
    if not encrypted:
        return None
    if encrypted.startswith((b"v10", b"v11", b"v20")) and master_key:
        try:
            nonce = encrypted[3:15]
            ciphertext = encrypted[15:]
            return AESGCM(master_key).decrypt(nonce, ciphertext, None).decode("utf-8", "replace")
        except Exception:
            return None
    return None


def read_user_cookie_rows(
    domain: str | None = None, *, limit: int = 5000, include_values: bool = False, all_profiles: bool = False
) -> dict[str, Any]:
    copied = _copy_readable(_fallback_cookie_paths(USER_CHROME_COOKIES, all_profiles=all_profiles))
    readable = [item for item in copied if item.get("ok") and item.get("tmp")]
    if not readable:
        errors = [
            f"{item.get('path')}: {item.get('error') or 'missing'}"
            for item in copied
            if item.get("error") or not item.get("exists")
        ]
        return {
            "ok": False,
            "error": "cookie_db_unreadable",
            "path": str(USER_CHROME_COOKIES),
            "checked": [
                {
                    "path": item.get("path"),
                    "exists": item.get("exists"),
                    "ok": item.get("ok"),
                    "error": item.get("error"),
                }
                for item in copied
            ],
            "detail": "; ".join(errors[-5:]),
            "recovery": "Close user Chrome or set AGENT_BROWSER_USER_CHROME_PROFILE to an unlocked profile.",
        }
    clause, params = _domain_clause(domain)
    rows: list[dict[str, Any]] = []
    master_key = get_chrome_master_key() if include_values else None
    profile_summaries: list[dict[str, Any]] = []
    try:
        remaining = limit
        for copied_item in readable:
            if remaining <= 0:
                break
            source = Path(str(copied_item["path"]))
            tmp_path = Path(copied_item["tmp"])
            profile = _profile_name_for_cookie_path(source)
            profile_count = 0
            try:
                con = sqlite3.connect(str(tmp_path))
                try:
                    cur = con.execute(
                        f"SELECT host_key,name,path,expires_utc,is_secure,is_httponly,encrypted_value,value FROM cookies{clause} LIMIT ?",
                        (*params, remaining),
                    )
                    raw_rows = cur.fetchall()
                except sqlite3.OperationalError:
                    cur = con.execute(
                        f"SELECT host_key,name,path,expires_utc,is_secure,is_httponly,encrypted_value FROM cookies{clause} LIMIT ?",
                        (*params, remaining),
                    )
                    raw_rows = [(*r, b"") for r in cur.fetchall()]
                for host, name, path, expires, secure, httponly, encrypted, value in raw_rows:
                    item = {
                        "host_key": host,
                        "name": name,
                        "path": path,
                        "expires_utc": expires,
                        "secure": bool(secure),
                        "httpOnly": bool(httponly),
                        "encrypted_len": len(encrypted or b""),
                        "value_present": bool(value),
                        "profile": profile,
                        "source": str(source),
                    }
                    if include_values:
                        item["value"] = decrypt_cookie_value(encrypted or b"", value, master_key)
                        item["decrypted"] = item["value"] is not None
                    rows.append(item)
                    profile_count += 1
                    remaining -= 1
                con.close()
                profile_summaries.append(
                    {"profile": profile, "source": str(source), "count": profile_count, "readable": True}
                )
            except Exception as exc:
                profile_summaries.append(
                    {"profile": profile, "source": str(source), "count": 0, "readable": False, "error": str(exc)}
                )
    finally:
        for copied_item in readable:
            tmp = copied_item.get("tmp")
            if tmp:
                Path(tmp).unlink(missing_ok=True)
    primary_source = next(
        (item["source"] for item in profile_summaries if item.get("count")),
        profile_summaries[0]["source"] if profile_summaries else str(USER_CHROME_COOKIES),
    )
    return {
        "ok": True,
        "domain": domain,
        "source": primary_source,
        "count": len(rows),
        "cookies": rows,
        "valuesIncluded": include_values,
        "masterKeyAvailable": bool(master_key) if include_values else None,
        "profiles": profile_summaries,
        "checked": [
            {"path": item.get("path"), "exists": item.get("exists"), "ok": item.get("ok"), "error": item.get("error")}
            for item in copied
        ],
        "allProfiles": all_profiles,
        "configuredProfile": USER_CHROME_PROFILE,
    }


def _chrome_expires_to_unix(value: int | float | None) -> float | None:
    if not value or value <= 0:
        return None
    return float(value) / 1_000_000 - CHROME_EPOCH_DELTA


def rows_to_cdp_cookies(rows: list[dict[str, Any]], *, limit: int = 300) -> list[dict[str, Any]]:
    cookies: list[dict[str, Any]] = []
    for row in rows:
        value = row.get("value")
        if value is None:
            continue
        item: dict[str, Any] = {
            "name": row.get("name") or "",
            "value": value,
            "domain": row.get("host_key") or "",
            "path": row.get("path") or "/",
            "secure": bool(row.get("secure")),
            "httpOnly": bool(row.get("httpOnly")),
        }
        expires = _chrome_expires_to_unix(row.get("expires_utc"))
        if expires is not None:
            item["expires"] = expires
        cookies.append(item)
        if len(cookies) >= limit:
            break
    return cookies


def write_cdp_cookies(cookies: list[dict[str, Any]], *, ws_url: str, timeout: float = 15.0) -> dict[str, Any]:
    if not cookies:
        return {"ok": False, "error": "no_decryptable_cookies"}
    result = cdp.node_cdp_call(ws_url, "Storage.setCookies", {"cookies": cookies}, timeout=timeout)
    if not result.get("ok"):
        return {"ok": False, "error": "Storage.setCookies failed", "details": result, "attempted": len(cookies)}
    return {"ok": True, "set": len(cookies), "response": result.get("response", {})}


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
