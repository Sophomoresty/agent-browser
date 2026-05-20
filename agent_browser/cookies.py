from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import cdp
from .config import LIVE_PORT, USER_CHROME_COOKIES, WINDOWS_HOME
from . import live

CHROME_EPOCH_DELTA = 11644473600


def _domain_clause(domain: str | None) -> tuple[str, tuple[Any, ...]]:
    if not domain:
        return "", ()
    return " WHERE host_key LIKE ?", (f"%{domain.lstrip('.')}%",)


def _fallback_cookie_paths(primary: Path) -> list[Path]:
    paths = [primary]
    user_data = WINDOWS_HOME / "AppData/Local/Google/Chrome/User Data"
    for profile in ("Profile 1", "Default"):
        p = user_data / profile / "Network/Cookies"
        if p not in paths:
            paths.append(p)
    return paths


def _copy_first_readable(paths: list[Path]) -> tuple[Path | None, Path | None, str | None]:
    last_error = None
    for cookie_path in paths:
        if not cookie_path.exists():
            continue
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            shutil.copy2(cookie_path, tmp_path)
            return cookie_path, tmp_path, None
        except Exception as exc:
            last_error = f"{cookie_path}: {exc}"
            tmp_path.unlink(missing_ok=True)
    return None, None, last_error


def get_chrome_master_key() -> bytes | None:
    local_state = WINDOWS_HOME / "AppData/Local/Google/Chrome/User Data/Local State"
    try:
        state = json.loads(local_state.read_text(encoding="utf-8"))
        encrypted = base64.b64decode(state["os_crypt"]["encrypted_key"])
        if encrypted.startswith(b"DPAPI"):
            encrypted = encrypted[5:]
        b64 = base64.b64encode(encrypted).decode()
        ps = "Add-Type -AssemblyName System.Security; " + f"$b=[Convert]::FromBase64String('{b64}'); " + "$p=[System.Security.Cryptography.ProtectedData]::Unprotect($b,$null,[System.Security.Cryptography.DataProtectionScope]::CurrentUser); [Convert]::ToBase64String($p)"
        proc = subprocess.run(["win-tool", "pwsh", "--", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20)
        wrapper = json.loads(proc.stdout)
        if wrapper.get("ok") and wrapper.get("returncode") == 0:
            return base64.b64decode(wrapper.get("stdout", "").strip())
    except FileNotFoundError:
        return None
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


def read_user_cookie_rows(domain: str | None = None, *, limit: int = 5000, include_values: bool = False) -> dict[str, Any]:
    source, tmp_path, error = _copy_first_readable(_fallback_cookie_paths(USER_CHROME_COOKIES))
    if not source or not tmp_path:
        return {"ok": False, "error": "cookie_db_unreadable", "path": str(USER_CHROME_COOKIES), "detail": error, "recovery": "Close user Chrome or set AGENT_BROWSER_USER_CHROME_PROFILE to an unlocked profile."}
    clause, params = _domain_clause(domain)
    rows: list[dict[str, Any]] = []
    master_key = get_chrome_master_key() if include_values else None
    try:
        con = sqlite3.connect(str(tmp_path))
        try:
            cur = con.execute(f"SELECT host_key,name,path,expires_utc,is_secure,is_httponly,encrypted_value,value FROM cookies{clause} LIMIT ?", (*params, limit))
            raw_rows = cur.fetchall()
        except sqlite3.OperationalError:
            cur = con.execute(f"SELECT host_key,name,path,expires_utc,is_secure,is_httponly,encrypted_value FROM cookies{clause} LIMIT ?", (*params, limit))
            raw_rows = [(*r, b"") for r in cur.fetchall()]
        for host, name, path, expires, secure, httponly, encrypted, value in raw_rows:
            item = {"host_key": host, "name": name, "path": path, "expires_utc": expires, "secure": bool(secure), "httpOnly": bool(httponly), "encrypted_len": len(encrypted or b""), "value_present": bool(value)}
            if include_values:
                item["value"] = decrypt_cookie_value(encrypted or b"", value, master_key)
                item["decrypted"] = item["value"] is not None
            rows.append(item)
        con.close()
    finally:
        tmp_path.unlink(missing_ok=True)
    return {"ok": True, "domain": domain, "source": str(source), "count": len(rows), "cookies": rows, "valuesIncluded": include_values, "masterKeyAvailable": bool(master_key) if include_values else None}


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
    from urllib.parse import urlparse

    return urlparse(url).hostname or ""


def live_cookie_rows(domain: str | None, *, port: int = LIVE_PORT, limit: int = 300) -> dict[str, Any]:
    sessions = live.live_sessions(port)
    if not sessions.get("ok"):
        return {"ok": False, "error": "live_bridge_unavailable", "details": sessions}
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for sess in sessions.get("sessions", []):
        url = sess.get("url") or ""
        host = _domain_from_url(url)
        if domain and domain.lstrip(".") not in host:
            continue
        result = live.live_execute(port, {"cmd": "cookies", "url": url}, session_id=str(sess.get("id")), timeout=10)
        data = (result.get("result") or {}).get("data") if result.get("ok") else None
        if not isinstance(data, list):
            continue
        for cookie in data:
            key = (cookie.get("domain") or "", cookie.get("name") or "", cookie.get("path") or "/")
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "host_key": cookie.get("domain") or host,
                "name": cookie.get("name") or "",
                "path": cookie.get("path") or "/",
                "expires_utc": 0,
                "secure": bool(cookie.get("secure")),
                "httpOnly": bool(cookie.get("httpOnly")),
                "sameSite": cookie.get("sameSite"),
                "value": cookie.get("value", ""),
                "decrypted": True,
                "source_url": url,
            })
            if len(rows) >= limit:
                break
        if len(rows) >= limit:
            break
    return {"ok": True, "domain": domain, "source": f"live-extension:{port}", "count": len(rows), "cookies": rows, "valuesIncluded": True, "masterKeyAvailable": None}
