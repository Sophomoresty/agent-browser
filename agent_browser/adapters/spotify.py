"""Spotify adapter — track/playlist metadata extraction."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class SpotifyAdapter(AdapterBase):
    domain = "spotify.com"
    domain_patterns = ["*.spotify.com", "open.spotify.com"]
    auth_mode = AuthMode.TOKEN
    tier = 2

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(
                name="extract",
                description="Extract track/playlist name, artist, duration, track count",
                params={},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        resource = self._parse_url(url)
        if not resource:
            return AdapterResult(ok=False, error="cannot parse Spotify URL")
        if action == "extract":
            return self._extract(resource)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _parse_url(self, url: str) -> dict | None:
        match = re.search(r"open\.spotify\.com/(track|album|playlist)/([A-Za-z0-9]+)", url)
        if match:
            return {"type": match.group(1), "id": match.group(2)}
        return None

    def _extract(self, resource: dict) -> AdapterResult:
        res_type = resource["type"]
        res_id = resource["id"]
        embed_url = f"https://open.spotify.com/embed/{res_type}/{res_id}"
        try:
            resp = self._http_get(embed_url, headers={"Referer": "https://open.spotify.com/"})
            html = resp.text
            import json

            match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html)
            if not match:
                return AdapterResult(ok=False, error="cannot parse embed page")
            data = json.loads(match.group(1))
            props = data.get("props", {}).get("pageProps", {})
            state = props.get("state", {}).get("data", {}).get("entity", {})
            if res_type == "track":
                return AdapterResult(
                    ok=True,
                    data={
                        "name": state.get("name", ""),
                        "artist": state.get("artists", [{}])[0].get("name", "") if state.get("artists") else "",
                        "duration_ms": state.get("duration_ms", 0),
                        "type": "track",
                        "id": res_id,
                    },
                )
            else:
                return AdapterResult(
                    ok=True,
                    data={
                        "name": state.get("name", ""),
                        "artist": state.get("artists", [{}])[0].get("name", "")
                        if state.get("artists")
                        else state.get("owner", {}).get("name", ""),
                        "track_count": state.get("trackCount", 0),
                        "type": res_type,
                        "id": res_id,
                    },
                )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def health_check(self) -> bool:
        try:
            resp = self._http_get("https://open.spotify.com/", headers={"Referer": ""})
            return resp.status_code == 200
        except Exception:
            return False
