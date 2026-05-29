"""Bilibili adapter — video extract & download with quality selection."""

from __future__ import annotations

import os
import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class BilibiliAdapter(AdapterBase):
    domain = "bilibili.com"
    domain_patterns = ["*.bilibili.com", "www.bilibili.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    QUALITY_MAP = {
        "8k": 127,
        "dolby": 126,
        "hdr": 125,
        "4k": 120,
        "1080p60": 116,
        "1080p+": 112,
        "1080p": 80,
        "720p": 64,
    }

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract video metadata (title, author, views, likes, coins, danmaku)",
                params={},
            ),
            "download": ActionDef(
                name="download",
                description="Download video stream URL via playurl API",
                params={"quality": "8k|4k|1080p60|1080p+|1080p|720p|best", "output": "output file path"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        bvid = self._extract_bvid(url)
        if not bvid:
            return AdapterResult(ok=False, error="cannot extract BV id from URL")
        if action == "extract":
            return self._extract(bvid)
        elif action == "download":
            quality = kwargs.get("quality", "best")
            output = kwargs.get("output")
            return self._download(bvid, quality, output)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_bvid(self, url: str) -> str | None:
        match = re.search(r"(BV[\w]+)", url)
        return match.group(1) if match else None

    def _get_cid(self, bvid: str) -> int | None:
        try:
            data = self._http_json(
                f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                headers={"Referer": "https://www.bilibili.com/"},
            )
            return data.get("data", {}).get("cid")
        except Exception:
            return None

    def _extract(self, bvid: str) -> AdapterResult:
        try:
            data = self._http_json(
                f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                headers={"Referer": "https://www.bilibili.com/"},
            )
            info = data.get("data", {})
            stat = info.get("stat", {})
            return AdapterResult(
                ok=True,
                data={
                    "title": info.get("title", ""),
                    "author": info.get("owner", {}).get("name", ""),
                    "views": stat.get("view", 0),
                    "likes": stat.get("like", 0),
                    "coins": stat.get("coin", 0),
                    "danmaku": stat.get("danmaku", 0),
                    "bvid": bvid,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _download(self, bvid: str, quality: str, output: str | None) -> AdapterResult:
        cid = self._get_cid(bvid)
        if not cid:
            return AdapterResult(ok=False, error="cannot get cid for video")

        qn = self.QUALITY_MAP.get(quality.lower(), 127) if quality != "best" else 127
        api_url = f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn={qn}&fnval=0&fourk=1"
        try:
            data = self._http_json(api_url, headers={"Referer": "https://www.bilibili.com/"})
            durl = data.get("data", {}).get("durl", [])
            if not durl:
                return AdapterResult(ok=False, error="no stream URL in API response")
            video_url = durl[0].get("url", "")
        except Exception as exc:
            return AdapterResult(ok=False, error=f"playurl API failed: {exc}")

        if not output:
            output = f"{bvid}_{qn}.flv"

        import httpx

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0",
            "Referer": "https://www.bilibili.com/",
        }
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())

        try:
            with httpx.Client(timeout=120, follow_redirects=True) as client:
                with client.stream("GET", video_url, headers=headers) as resp:
                    resp.raise_for_status()
                    from agent_browser.media_common import ensure_output_dir

                    ensure_output_dir(output)
                    with open(output, "wb") as f:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            f.write(chunk)
        except Exception as exc:
            return AdapterResult(ok=False, error=f"download failed: {exc}")

        size = os.path.getsize(output) if os.path.exists(output) else 0
        return AdapterResult(
            ok=True,
            artifacts=[output],
            data={
                "size_bytes": size,
                "quality": quality,
                "bvid": bvid,
            },
        )

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.bilibili.com/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
