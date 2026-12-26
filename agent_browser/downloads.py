"""Stream the response from one page. Never change a shared browser's download directory."""

from __future__ import annotations

import base64
import hashlib
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import unquote_to_bytes, urljoin, urlsplit

from . import cdp
from .config import BRIDGE_PORT
from .context_store import ContextError


def _stream(client, url: str, file: BinaryIO, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout

    def request(method, **params):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ContextError("download_timeout")
        return client.call(method, _timeout=remaining, **params)

    frame = request("Page.getFrameTree").get("frameTree", {}).get("frame", {})
    url = urljoin(frame.get("url", ""), url)
    if not frame.get("id") or urlsplit(url).scheme not in {"http", "https", "blob"}:
        return {"ok": False, "error": "invalid_download_source"}
    options = {"disableCache": True, "includeCredentials": True}
    if frame.get("loaderId"):
        options["loaderId"] = frame["loaderId"]
    resource = request("Network.loadNetworkResource", frameId=frame["id"], url=url, options=options).get("resource", {})
    handle = resource.get("stream")
    status = int(resource.get("httpStatusCode") or 0)
    if resource.get("success") is not True or not handle or not 200 <= status < 300:
        return {"ok": False, "error": "download_response_failed", "status": status}
    headers = {k.lower(): v for k, v in (resource.get("headers") or {}).items()}
    if status == 206:
        return {"ok": False, "error": "partial_download_response", "status": status}
    # This connection is dedicated to the download. Disconnect also frees an
    # incomplete stream on timeout, without a second GET or a second command.
    while True:
        chunk = request("IO.read", handle=handle, size=256 * 1024)
        data = chunk.get("data")
        if not isinstance(data, str) or (not data and not chunk.get("eof")):
            return {"ok": False, "error": "invalid_download_chunk"}
        file.write(base64.b64decode(data, validate=True) if chunk.get("base64Encoded") else data.encode())
        if chunk.get("eof") is True:
            break
    request("IO.close", handle=handle)
    declared = headers.get("content-length")
    if declared is not None and headers.get("content-encoding", "identity") == "identity":
        if not str(declared).isdecimal() or file.tell() != int(declared):
            return {"ok": False, "error": "download_length_mismatch"}
    return {"ok": True, "method": "cdp-stream", "status": status}


def _receive(url: str, file: BinaryIO, port: int, target_id: str, timeout: float) -> dict[str, Any]:
    if url.startswith("data:"):
        header, delimiter, data = url.partition(",")
        if not delimiter:
            return {"ok": False, "error": "invalid_data_url"}
        raw = unquote_to_bytes(data)
        file.write(base64.b64decode(raw, validate=True) if ";base64" in header else raw)
        return {"ok": True, "method": "direct-data-url"}
    temporary = not target_id
    if temporary:
        created = cdp.new_tab(port, "about:blank")
        target_id = (created.get("tab") or {}).get("id", "")
        if not created.get("ok") or not target_id:
            return {"ok": False, "error": created.get("error") or "download_target_unconfirmed"}
    result: dict[str, Any] = {}
    try:
        with cdp.page_connection(port, target_id) as client:
            result = _stream(client, url, file, timeout)
    except ContextError as exc:
        result = {"ok": False, "error": exc.code, **exc.data}
    finally:
        if temporary and not cdp.close_tab(port, target_id):
            result.update(ok=False, error="download_target_cleanup_failed")
    return {**result, "tempTargetId" if temporary else "targetId": target_id}


def browser_download(
    url: str,
    output: Path,
    *,
    port: int = BRIDGE_PORT,
    timeout: float = 60.0,
    target_id: str = "",
) -> dict[str, Any]:
    """Commit a non-empty, verified file atomically. A failed transfer leaves existing files untouched."""
    if not math.isfinite(timeout) or timeout <= 0:
        return {"ok": False, "error": "invalid_download_timeout"}
    output = output.expanduser().absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".ab-download-") as folder:
        partial = Path(folder) / "response"
        try:
            with partial.open("w+b") as file:
                result = _receive(url, file, port, target_id, timeout)
                if not result.get("ok"):
                    return result
                size = file.tell()
                if not size:
                    return {"ok": False, "error": "empty_download"}
                file.seek(0)
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            os.replace(partial, output)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": "download_failed", "detail": type(exc).__name__}
    return {**result, "path": str(output), "size": size, "sha256": digest}
