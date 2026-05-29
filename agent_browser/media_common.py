"""Common media download utilities — shared by HLS and DASH engines."""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class DownloadProgress:
    total_segments: int = 0
    downloaded: int = 0
    failed: int = 0
    bytes_downloaded: int = 0
    start_time: float = 0.0

    @property
    def progress(self) -> float:
        if self.total_segments == 0:
            return 0.0
        return self.downloaded / self.total_segments

    @property
    def elapsed(self) -> float:
        return time.time() - self.start_time if self.start_time else 0.0

    def to_agent_dict(self) -> dict[str, Any]:
        return {
            "progress": round(self.progress, 3),
            "downloaded": f"{self.downloaded}/{self.total_segments}",
            "bytes": self.bytes_downloaded,
            "elapsed_s": round(self.elapsed, 1),
        }


def get_cookies_for_domain(domain: str, port: int = 19222) -> dict[str, str]:
    """Get cookies from browser for a domain via cookie-sync read."""
    try:
        from agent_browser.cookies import read_cookies_for_domain
        cookies = read_cookies_for_domain(domain, port)
        return {c["name"]: c["value"] for c in cookies if c.get("name")}
    except Exception:
        return {}


def cookies_to_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


def ensure_output_dir(output_path: str) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def merge_segments(segment_paths: list[str], output_path: str) -> bool:
    """Concatenate TS segments into a single file."""
    out = Path(output_path)
    with open(out, "wb") as outf:
        for seg_path in segment_paths:
            if os.path.exists(seg_path):
                with open(seg_path, "rb") as inf:
                    outf.write(inf.read())
    return out.stat().st_size > 0


def try_ffmpeg_remux(input_path: str, output_path: str) -> bool:
    """Try to remux .ts to .mp4 using ffmpeg if available."""
    import subprocess
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", input_path, "-c", "copy", output_path],
            capture_output=True, timeout=120
        )
        return result.returncode == 0 and os.path.exists(output_path)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
