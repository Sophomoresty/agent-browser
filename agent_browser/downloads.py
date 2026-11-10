from __future__ import annotations

import base64
import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes

from . import bridge, cdp
from .config import ARTIFACT_DIR, BRIDGE_PORT, IS_DARWIN, WINDOWS_HOME


def wait_stable(path: Path, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    last = -1
    stable = 0
    while time.time() < deadline:
        if path.exists():
            size = path.stat().st_size
            if size > 0 and size == last:
                stable += 1
                if stable >= 2:
                    return True
            else:
                stable = 0
            last = size
        time.sleep(0.5)
    return path.exists() and path.stat().st_size > 0


def data_url_download(url: str, output: Path) -> dict[str, Any]:
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        if url.startswith("data:"):
            header, _, payload = url.partition(",")
            raw = base64.b64decode(payload) if ";base64" in header else unquote_to_bytes(payload)
            output.write_bytes(raw)
            return _landed(output, "direct-data-url")
        return {"ok": False, "error": "direct_download_disabled", "path": str(output)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "path": str(output)}


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _landed(path: Path, method: str, **extra: Any) -> dict[str, Any]:
    return {
        "ok": True,
        "path": str(path),
        "size": path.stat().st_size,
        "sha256": file_sha256(path),
        "method": method,
        **extra,
    }


def _wsl_to_windows_path(path: Path | str) -> str | None:
    s = str(path)
    if len(s) >= 3 and s[1:3] in {":\\", ":/"}:
        return s.replace("/", "\\")
    if s.startswith("/mnt/") and len(s) > 7 and s[6] == "/":
        drive = s[5].upper()
        rest = s[7:].replace("/", "\\")
        return f"{drive}:\\{rest}"
    return None


def _prepare_download_paths(output: Path) -> dict[str, Any]:
    if IS_DARWIN:
        output.parent.mkdir(parents=True, exist_ok=True)
        return {
            "download_dir": output.parent,
            "download_dir_win": str(output.parent),
            "expected": output,
            "copy_back": False,
        }
    output_parent_win = _wsl_to_windows_path(output.parent)
    if output_parent_win:
        output.parent.mkdir(parents=True, exist_ok=True)
        return {
            "download_dir": output.parent,
            "download_dir_win": output_parent_win,
            "expected": output,
            "copy_back": False,
        }
    staging = WINDOWS_HOME / "AppData/Local/agent-browser-cli/downloads"
    staging.mkdir(parents=True, exist_ok=True)
    return {
        "download_dir": staging,
        "download_dir_win": _wsl_to_windows_path(staging),
        "expected": staging / output.name,
        "copy_back": True,
    }


def _clear_previous(path: Path) -> None:
    for candidate in (path, path.with_suffix(path.suffix + ".crdownload")):
        try:
            if candidate.exists():
                candidate.unlink()
        except Exception:
            pass


def _copy_or_move_landed(landed: Path, output: Path, *, method: str, **extra: Any) -> dict[str, Any]:
    output.parent.mkdir(parents=True, exist_ok=True)
    if landed.resolve() != output.resolve():
        shutil.copy2(landed, output)
    return _landed(output, method, landed_as=landed.name, **extra)


def _browser_fetch_from_tab(url: str, output: Path, *, port: int, target_id: str, timeout: float) -> dict[str, Any]:
    script = f"""
(async () => {{
  const targetUrl = {json.dumps(url)};
  const response = await fetch(targetUrl, {{credentials:'include'}});
  const buffer = await response.arrayBuffer();
  const bytes = new Uint8Array(buffer);
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {{
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }}
  return {{
    ok: response.ok,
    status: response.status,
    url: response.url,
    contentType: response.headers.get('content-type') || '',
    contentDisposition: response.headers.get('content-disposition') || '',
    size: bytes.length,
    bodyBase64: btoa(binary)
  }};
}})()
"""
    result = cdp.eval_tab(port, target_id, script, timeout=max(timeout, 10.0))
    value = result.get("response", {}).get("result", {}).get("result", {}).get("value") if result.get("ok") else None
    if not isinstance(value, dict) or not value.get("bodyBase64"):
        return {"ok": False, "error": "browser_fetch_failed", "details": result}
    if not value.get("ok"):
        return {
            "ok": False,
            "error": "browser_fetch_http_error",
            "status": value.get("status"),
            "url": value.get("url"),
        }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(base64.b64decode(value["bodyBase64"]))
    return _landed(
        output,
        "browser-fetch",
        status=value.get("status"),
        source_url=value.get("url"),
        contentType=value.get("contentType"),
        contentDisposition=value.get("contentDisposition"),
    )


def _close_temp_target_safely(port: int, target_id: str) -> None:
    try:
        page_tabs = [tab for tab in cdp.tabs(port) if tab.get("type") == "page"]
        others = [tab for tab in page_tabs if tab.get("id") != target_id]
        if not others:
            cdp.new_tab(port, "about:blank")
            bridge.hide_managed_chrome_if_needed()
    except Exception:
        pass
    cdp.close_tab(port, target_id)
    bridge.hide_managed_chrome_if_needed()


def browser_download(
    url: str, output: Path, *, port: int = BRIDGE_PORT, timeout: float = 60.0, allow_direct: bool = False
) -> dict[str, Any]:
    if url.startswith("data:"):
        return data_url_download(url, output)
    info = cdp.version(port)
    if not info or not info.get("webSocketDebuggerUrl"):
        return {
            "ok": False,
            "error": "bridge_not_ready",
            "expected_path": str(output),
            "recovery": "agent-browser-cli bridge-up ",
        }
    paths = _prepare_download_paths(output)
    expected = Path(paths["expected"])
    _clear_previous(expected)
    download_dir_win = paths.get("download_dir_win")
    if not download_dir_win:
        return {
            "ok": False,
            "error": "download_dir_not_windows_loadable",
            "expected_path": str(output),
            "staging": str(paths.get("download_dir")),
        }
    res = cdp.node_cdp_call(
        info["webSocketDebuggerUrl"],
        "Browser.setDownloadBehavior",
        {"behavior": "allow", "downloadPath": download_dir_win},
        timeout=10,
    )
    if not res.get("ok"):
        return {"ok": False, "error": "set download behavior failed", "details": res}
    created = cdp.node_cdp_call(info["webSocketDebuggerUrl"], "Target.createTarget", {"url": url}, timeout=10)
    target_id = created.get("response", {}).get("result", {}).get("targetId") if created.get("ok") else None
    hide_result = bridge.hide_managed_chrome_if_needed()
    try:
        ok = wait_stable(expected, timeout=timeout)
        if ok:
            return _copy_or_move_landed(
                expected,
                output,
                method="cdp",
                downloadDir=download_dir_win,
                tempTargetId=target_id,
                hideResult=hide_result,
            )
        candidates = sorted(
            Path(paths["download_dir"]).glob("*"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True
        )
        for candidate in candidates[:5]:
            if candidate.is_file() and not candidate.name.endswith(".crdownload") and wait_stable(candidate, timeout=2):
                return _copy_or_move_landed(
                    candidate,
                    output,
                    method="cdp",
                    downloadDir=download_dir_win,
                    tempTargetId=target_id,
                    hideResult=hide_result,
                )
        if target_id:
            fetched = _browser_fetch_from_tab(url, output, port=port, target_id=target_id, timeout=min(timeout, 60.0))
            if fetched.get("ok"):
                fetched["tempTargetId"] = target_id
                fetched["hideResult"] = hide_result
                return fetched
        if allow_direct:
            return {
                "ok": False,
                "error": "direct_http_fallback_removed",
                "expected_path": str(output),
                "target_id": target_id,
                "hideResult": hide_result,
                "recovery": "use browser-authenticated download or data: URL fixture",
            }
        return {
            "ok": False,
            "error": "download_not_landed",
            "expected_path": str(output),
            "download_dir": str(paths["download_dir"]),
            "download_dir_win": download_dir_win,
            "target_id": target_id,
            "hideResult": hide_result,
        }
    finally:
        if target_id:
            _close_temp_target_safely(port, str(target_id))


def default_output(filename: str | None = None) -> Path:
    name = filename or f"download-{int(time.time())}"
    return ARTIFACT_DIR / "downloads" / name
