"""TikTok adapter — video extract & download."""

from __future__ import annotations

import os
import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class TiktokAdapter(AdapterBase):
    domain = "tiktok.com"
    domain_patterns = ["*.tiktok.com", "www.tiktok.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract video metadata (title, author, likes, shares, comments)",
                params={},
            ),
            "download": ActionDef(
                name="download",
                description="Download video",
                params={"quality": "best|720p", "output": "output file path"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        video_id = self._extract_video_id(url)
        if not video_id:
            return AdapterResult(ok=False, error="cannot extract video ID from URL")
        if action == "extract":
            return self._extract(video_id)
        elif action == "download":
            quality = kwargs.get("quality", "best")
            output = kwargs.get("output")
            return self._download(video_id, quality, output)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_video_id(self, url: str) -> str | None:
        match = re.search(r"/video/(\d+)", url)
        return match.group(1) if match else None

    def _extract(self, video_id: str) -> AdapterResult:
        api_url = f"https://api22-normal-c-useast2a.tiktokv.com/aweme/v1/feed/?aweme_id={video_id}"
        try:
            data = self._http_json(api_url, headers={"Referer": "https://www.tiktok.com/"})
            items = data.get("aweme_list", [])
            if not items:
                return AdapterResult(ok=False, error="video not found")
            item = items[0]
            stats = item.get("statistics", {})
            return AdapterResult(
                ok=True,
                data={
                    "title": item.get("desc", ""),
                    "author": item.get("author", {}).get("nickname", ""),
                    "author_id": item.get("author", {}).get("unique_id", ""),
                    "likes": stats.get("digg_count", 0),
                    "shares": stats.get("share_count", 0),
                    "comments": stats.get("comment_count", 0),
                    "plays": stats.get("play_count", 0),
                    "video_id": video_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _download(self, video_id: str, quality: str, output: str | None) -> AdapterResult:
        api_url = f"https://api22-normal-c-useast2a.tiktokv.com/aweme/v1/feed/?aweme_id={video_id}"
        try:
            data = self._http_json(api_url, headers={"Referer": "https://www.tiktok.com/"})
            items = data.get("aweme_list", [])
            if not items:
                return AdapterResult(ok=False, error="video not found")
            item = items[0]
            video = item.get("video", {})
            play_addr = video.get("play_addr", {})
            url_list = play_addr.get("url_list", [])
            video_url = url_list[0] if url_list else None
        except Exception as exc:
            return AdapterResult(ok=False, error=f"API failed: {exc}")

        if not video_url:
            return AdapterResult(ok=False, error="no video URL found")

        if not output:
            output = f"tiktok_{video_id}.mp4"

        import httpx

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0",
            "Referer": "https://www.tiktok.com/",
        }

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
                "video_id": video_id,
            },
        )

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.tiktok.com/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
