"""YouTube adapter — video extract & download via yt-dlp bridge."""

from __future__ import annotations

import re
import subprocess

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class YoutubeAdapter(AdapterBase):
    domain = "youtube.com"
    domain_patterns = ["*.youtube.com", "www.youtube.com", "youtu.be"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract video title, author, views, likes, description",
                params={},
                requires_auth=False,
            ),
            "download": ActionDef(
                name="download",
                description="Download video via yt-dlp subprocess",
                params={"quality": "best|1080p|720p|480p", "output": "output file path"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action == "extract":
            return self._extract(url)
        elif action == "download":
            quality = kwargs.get("quality", "best")
            output = kwargs.get("output")
            return self._download(url, quality, output)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract(self, url: str) -> AdapterResult:
        try:
            import json

            result = subprocess.run(
                ["yt-dlp", "--dump-json", "--no-download", url],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode != 0:
                return AdapterResult(ok=False, error=result.stderr.strip() or "yt-dlp failed")
            data = json.loads(result.stdout)
            return AdapterResult(
                ok=True,
                data={
                    "title": data.get("title", ""),
                    "author": data.get("uploader", ""),
                    "views": data.get("view_count", 0),
                    "likes": data.get("like_count", 0),
                    "description": data.get("description", "")[:500],
                    "duration_s": data.get("duration", 0),
                    "video_id": data.get("id", ""),
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _download(self, url: str, quality: str, output: str | None) -> AdapterResult:
        cmd = ["yt-dlp"]
        if quality != "best":
            height = re.search(r"(\d+)", quality)
            if height:
                cmd += ["-f", f"bestvideo[height<={height.group(1)}]+bestaudio/best[height<={height.group(1)}]"]
        if output:
            cmd += ["-o", output]
        cmd.append(url)

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if result.returncode != 0:
                return AdapterResult(ok=False, error=result.stderr.strip()[:200] or "yt-dlp download failed")
            return AdapterResult(ok=True, data={"quality": quality, "url": url})
        except subprocess.TimeoutExpired:
            return AdapterResult(ok=False, error="yt-dlp download timed out (10min)")
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            result = subprocess.run(["yt-dlp", "--version"], capture_output=True, text=True, timeout=5)
            return result.returncode == 0
        except Exception:
            return False
