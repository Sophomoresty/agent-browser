"""Xiaohongshu (小红书) adapter — note extract & media download."""

from __future__ import annotations

import os
import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class XiaohongshuAdapter(AdapterBase):
    domain = "xiaohongshu.com"
    domain_patterns = ["*.xiaohongshu.com", "www.xiaohongshu.com"]
    auth_mode = AuthMode.COOKIE
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract note metadata (title, content, author, likes, collects, images)",
                params={},
            ),
            "download": ActionDef(
                name="download",
                description="Download images/video from note",
                params={"output_dir": "output directory"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        note_id = self._extract_note_id(url)
        if not note_id:
            return AdapterResult(ok=False, error="cannot extract note ID from URL")
        if action == "extract":
            return self._extract(note_id)
        elif action == "download":
            output_dir = kwargs.get("output_dir", ".")
            return self._download(note_id, output_dir)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _extract_note_id(self, url: str) -> str | None:
        match = re.search(r"/explore/([a-f0-9]+)", url) or re.search(r"/discovery/item/([a-f0-9]+)", url)
        if not match:
            match = re.search(r"note_id=([a-f0-9]+)", url)
        return match.group(1) if match else None

    def _extract(self, note_id: str) -> AdapterResult:
        api_url = f"https://edith.xiaohongshu.com/api/sns/web/v1/feed?note_id={note_id}"
        try:
            data = self._http_json(api_url, headers={"Referer": "https://www.xiaohongshu.com/"})
            items = data.get("data", {}).get("items", [])
            if not items:
                return AdapterResult(ok=False, error="note not found")
            note = items[0].get("note_card", {})
            interact = note.get("interact_info", {})
            image_list = note.get("image_list", [])
            images = [img.get("url_default", "") for img in image_list if img.get("url_default")]
            return AdapterResult(
                ok=True,
                data={
                    "title": note.get("title", ""),
                    "content": note.get("desc", ""),
                    "author": note.get("user", {}).get("nickname", ""),
                    "likes": interact.get("liked_count", "0"),
                    "collects": interact.get("collected_count", "0"),
                    "images": images,
                    "note_id": note_id,
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _download(self, note_id: str, output_dir: str) -> AdapterResult:
        extract_result = self._extract(note_id)
        if not extract_result.ok:
            return extract_result

        images = extract_result.data.get("images", [])
        extract_result.data.get("video_url")
        artifacts = []

        import httpx

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0",
            "Referer": "https://www.xiaohongshu.com/",
        }
        os.makedirs(output_dir, exist_ok=True)

        try:
            with httpx.Client(timeout=60, follow_redirects=True) as client:
                for i, img_url in enumerate(images):
                    out_path = os.path.join(output_dir, f"{note_id}_{i}.jpg")
                    resp = client.get(img_url, headers=headers)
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
                "note_id": note_id,
            },
        )

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://www.xiaohongshu.com/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
