"""Douyin (抖音) adapter — video download with quality selection."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class DouyinAdapter(AdapterBase):
    domain = "douyin.com"
    domain_patterns = ["*.douyin.com", "www.douyin.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "download": ActionDef(
                name="download",
                description="Download video with quality selection",
                params={"quality": "1080p|720p|540p|best", "output": "output file path"},
            ),
            "extract": ActionDef(
                name="extract",
                description="Extract video metadata (title, author, stats)",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        video_id = self._extract_video_id(url)
        if not video_id:
            return AdapterResult(ok=False, error="cannot extract video ID from URL")

        if action == "extract":
            return self._extract(url, video_id)
        elif action == "download":
            quality = kwargs.get("quality", "best")
            output = kwargs.get("output")
            return self._download(url, video_id, quality, output)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_video_id(self, url: str) -> str | None:
        match = re.search(r"/video/(\d+)", url)
        return match.group(1) if match else None

    def _extract(self, url: str, video_id: str) -> AdapterResult:
        api_url = f"https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id={video_id}&aid=6383"
        try:
            resp = self._http_get(api_url, headers={"Referer": "https://www.douyin.com/"})
            data = resp.json()
            detail = data.get("aweme_detail", {})
            return AdapterResult(
                ok=True,
                data={
                    "title": detail.get("desc", ""),
                    "author": detail.get("author", {}).get("nickname", ""),
                    "author_id": detail.get("author", {}).get("unique_id", ""),
                    "likes": detail.get("statistics", {}).get("digg_count", 0),
                    "comments": detail.get("statistics", {}).get("comment_count", 0),
                    "shares": detail.get("statistics", {}).get("share_count", 0),
                    "duration_s": detail.get("video", {}).get("duration", 0) / 1000,
                    "video_id": video_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _download(self, url: str, video_id: str, quality: str, output: str | None) -> AdapterResult:
        api_url = f"https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id={video_id}&aid=6383"
        try:
            resp = self._http_get(api_url, headers={"Referer": "https://www.douyin.com/"})
            data = resp.json()
        except Exception as exc:
            from agent_browser.exitcodes import EX_TEMPFAIL

            return AdapterResult(ok=False, error=f"API request failed: {exc}", exit_code=EX_TEMPFAIL)

        detail = data.get("aweme_detail", {})
        video = detail.get("video", {})

        video_url = self._select_quality_url(video, quality)
        if not video_url:
            play_addr = video.get("play_addr", {})
            url_list = play_addr.get("url_list", [])
            video_url = url_list[0] if url_list else None

        if not video_url:
            return AdapterResult(ok=False, error="no video URL found in API response")

        if not output:
            title = detail.get("desc", video_id)[:50].strip()
            safe_title = re.sub(r'[<>:"/\\|?*]', "_", title)
            output = f"{safe_title}_{video_id}.mp4"

        import httpx

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0",
            "Referer": "https://www.douyin.com/",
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

        import os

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

    def _select_quality_url(self, video: dict, quality: str) -> str | None:
        bit_rate = video.get("bit_rate", [])
        if not bit_rate:
            return None

        quality_map = {"1080p": 1080, "720p": 720, "540p": 540, "480p": 480}
        target_height = quality_map.get(quality.lower(), 0)

        sorted_rates = sorted(bit_rate, key=lambda x: x.get("bit_rate", 0), reverse=True)

        if target_height and quality != "best":
            for rate in sorted_rates:
                play_addr = rate.get("play_addr", {})
                height = play_addr.get("height", 0)
                if height <= target_height:
                    urls = play_addr.get("url_list", [])
                    if urls:
                        return urls[0]

        if sorted_rates:
            play_addr = sorted_rates[0].get("play_addr", {})
            urls = play_addr.get("url_list", [])
            if urls:
                return urls[0]

        return None

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.douyin.com/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
