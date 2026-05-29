"""Instagram adapter — post extraction & media download."""

from __future__ import annotations

import os
import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class InstagramAdapter(AdapterBase):
    domain = "instagram.com"
    domain_patterns = ["*.instagram.com", "www.instagram.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract post caption, author, likes, comments",
                params={},
            ),
            "download": ActionDef(
                name="download",
                description="Download images/video from post",
                params={"output_dir": "output directory"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        shortcode = self._extract_shortcode(url)
        if not shortcode:
            return AdapterResult(ok=False, error="cannot extract shortcode from URL")
        if action == "extract":
            return self._extract(shortcode)
        elif action == "download":
            output_dir = kwargs.get("output_dir", ".")
            return self._download(shortcode, output_dir)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_shortcode(self, url: str) -> str | None:
        match = re.search(r"/(p|reel|reels)/([A-Za-z0-9_-]+)", url)
        return match.group(2) if match else None

    def _extract(self, shortcode: str) -> AdapterResult:
        api_url = f"https://www.instagram.com/api/v1/media/by/shortcode/{shortcode}/"
        try:
            data = self._http_json(
                api_url,
                headers={
                    "Referer": "https://www.instagram.com/",
                    "X-IG-App-ID": "936619743392459",
                },
            )
            items = data.get("items", [data]) if "items" in data else [data]
            item = items[0] if items else {}
            caption = item.get("caption", {}) or {}
            user = item.get("user", {})
            return AdapterResult(
                ok=True,
                data={
                    "caption": caption.get("text", ""),
                    "author": user.get("username", ""),
                    "likes": item.get("like_count", 0),
                    "comments": item.get("comment_count", 0),
                    "shortcode": shortcode,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _download(self, shortcode: str, output_dir: str) -> AdapterResult:
        api_url = f"https://www.instagram.com/api/v1/media/by/shortcode/{shortcode}/"
        try:
            data = self._http_json(
                api_url,
                headers={
                    "Referer": "https://www.instagram.com/",
                    "X-IG-App-ID": "936619743392459",
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=f"API failed: {exc}")

        items = data.get("items", [data]) if "items" in data else [data]
        item = items[0] if items else {}
        media_urls = []

        carousel = item.get("carousel_media", [])
        if carousel:
            for m in carousel:
                candidates = m.get("image_versions2", {}).get("candidates", [])
                if candidates:
                    media_urls.append(candidates[0].get("url", ""))
        else:
            video_url = item.get("video_versions", [{}])[0].get("url") if item.get("video_versions") else None
            if video_url:
                media_urls.append(video_url)
            else:
                candidates = item.get("image_versions2", {}).get("candidates", [])
                if candidates:
                    media_urls.append(candidates[0].get("url", ""))

        if not media_urls:
            return AdapterResult(ok=False, error="no media URLs found")

        import httpx

        os.makedirs(output_dir, exist_ok=True)
        artifacts = []
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0",
        }

        try:
            with httpx.Client(timeout=60, follow_redirects=True) as client:
                for i, murl in enumerate(media_urls):
                    ext = ".mp4" if "video" in murl else ".jpg"
                    out_path = os.path.join(output_dir, f"{shortcode}_{i}{ext}")
                    resp = client.get(murl, headers=headers)
                    resp.raise_for_status()
                    with open(out_path, "wb") as f:
                        f.write(resp.content)
                    artifacts.append(out_path)
        except Exception as exc:
            return AdapterResult(ok=False, error=f"download failed: {exc}")

        return AdapterResult(
            ok=True,
            artifacts=artifacts,
            data={
                "count": len(artifacts),
                "shortcode": shortcode,
            },
        )

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.instagram.com/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
