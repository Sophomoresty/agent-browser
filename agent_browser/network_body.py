"""Network body capture — full response body storage and HAR export."""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any

from agent_browser.transport import ws_cdp_call

_BODY_CACHE_DIR = Path(
    os.environ.get("AB_NETWORK_BODY_DIR", os.path.expanduser("~/.local/share/agent-browser-cli/network_bodies"))
)
_MAX_BODY_MEMORY = 1024 * 1024 # 1MB — larger bodies go to disk


class NetworkBodyCapture:
    """Captures and stores response bodies from network requests."""

    def __init__(self, target_id: str, chrome_port: int = 19221):
        self._target_id = target_id
        self._chrome_port = chrome_port
        self._bodies: dict[str, dict] = {}
        _BODY_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def get_body(self, request_id: str) -> dict[str, Any]:
        if request_id in self._bodies:
            return self._bodies[request_id]

        result = ws_cdp_call(
            self._target_id,
            "Network.getResponseBody",
            {"requestId": request_id},
            chrome_port=self._chrome_port,
            timeout=15.0,
        )
        if not result.get("ok"):
            return {"ok": False, "error": result.get("error", "failed to get body")}

        resp = result.get("response", {}).get("result", {})
        body = resp.get("body", "")
        is_base64 = resp.get("base64Encoded", False)

        if is_base64:
            raw = base64.b64decode(body)
            size = len(raw)
        else:
            size = len(body.encode("utf-8"))

        entry = {
            "ok": True,
            "requestId": request_id,
            "body": body if size <= _MAX_BODY_MEMORY else None,
            "base64Encoded": is_base64,
            "size": size,
            "truncated": size > _MAX_BODY_MEMORY,
        }

        if size > _MAX_BODY_MEMORY:
            disk_path = _BODY_CACHE_DIR / f"{request_id}.bin"
            with open(disk_path, "wb") as f:
                f.write(raw if is_base64 else body.encode("utf-8"))
            entry["disk_path"] = str(disk_path)

        self._bodies[request_id] = entry
        return entry

    def export_har(self, requests: list[dict], output_path: str) -> dict[str, Any]:
        """Export captured requests to HAR 1.2 format."""
        entries = []
        for req in requests:
            entry = {
                "startedDateTime": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(req.get("timestamp", 0))),
                "time": 0,
                "request": {
                    "method": req.get("method", "GET"),
                    "url": req.get("url", ""),
                    "httpVersion": "HTTP/1.1",
                    "headers": [],
                    "queryString": [],
                    "cookies": [],
                    "headersSize": -1,
                    "bodySize": -1,
                },
                "response": {
                    "status": req.get("status", 0),
                    "statusText": "",
                    "httpVersion": "HTTP/1.1",
                    "headers": [],
                    "cookies": [],
                    "content": {"size": 0, "mimeType": ""},
                    "redirectURL": "",
                    "headersSize": -1,
                    "bodySize": -1,
                },
                "cache": {},
                "timings": {"send": 0, "wait": 0, "receive": 0},
            }

            request_id = req.get("requestId")
            if request_id:
                body_data = self.get_body(request_id)
                if body_data.get("ok") and body_data.get("body"):
                    entry["response"]["content"] = {
                        "size": body_data.get("size", 0),
                        "mimeType": req.get("mimeType", ""),
                        "text": body_data["body"],
                        "encoding": "base64" if body_data.get("base64Encoded") else None,
                    }

            entries.append(entry)

        har = {
            "log": {
                "version": "1.2",
                "creator": {"name": "agent-browser-cli", "version": "1.0.0"},
                "entries": entries,
            }
        }

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w") as f:
            json.dump(har, f, indent=2)

        return {"ok": True, "path": output_path, "entries": len(entries)}
