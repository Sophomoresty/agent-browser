"""HLS download engine — m3u8 parsing, segment download, AES decryption."""

from __future__ import annotations

import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urljoin

import httpx
import m3u8

from agent_browser.media_common import (
    DownloadProgress,
    cookies_to_header,
    ensure_output_dir,
    get_cookies_for_domain,
    merge_segments,
    try_ffmpeg_remux,
)


def download_hls(
    m3u8_url: str,
    output_path: str,
    *,
    quality: str | None = None,
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    max_workers: int = 8,
    on_progress: Any = None,
) -> dict[str, Any]:
    """Download HLS stream to file.

    Returns envelope-compatible dict with ok, artifacts, progress.
    """
    output = ensure_output_dir(output_path)

    if cookies is None:
        from urllib.parse import urlparse

        domain = urlparse(m3u8_url).netloc
        cookies = get_cookies_for_domain(domain)

    req_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0"}
    if headers:
        req_headers.update(headers)
    if cookies:
        req_headers["Cookie"] = cookies_to_header(cookies)

    try:
        playlist = m3u8.load(m3u8_url, headers=req_headers)
    except Exception as exc:
        return {"ok": False, "error": f"m3u8 parse failed: {exc}"}

    if playlist.is_variant:
        variant = _select_variant(playlist, quality)
        if not variant:
            return {"ok": False, "error": "no suitable variant found"}
        media_url = urljoin(m3u8_url, variant.uri)
        try:
            playlist = m3u8.load(media_url, headers=req_headers)
        except Exception as exc:
            return {"ok": False, "error": f"media playlist parse failed: {exc}"}

    segments = playlist.segments
    if not segments:
        return {"ok": False, "error": "no segments in playlist"}

    key_cache: dict[str, bytes] = {}
    key_cache_lock = threading.Lock()
    progress = DownloadProgress(total_segments=len(segments))
    progress.start_time = __import__("time").time()

    tmp_dir = tempfile.mkdtemp(prefix="ab_hls_")
    segment_paths: list[str] = []
    failed_segments: list[int] = []

    def download_segment(idx: int, seg) -> tuple[int, str | None]:
        seg_url = urljoin(m3u8_url, seg.uri)
        seg_path = os.path.join(tmp_dir, f"seg_{idx:05d}.ts")
        try:
            with httpx.Client(timeout=30, follow_redirects=True) as client:
                resp = client.get(seg_url, headers=req_headers)
                resp.raise_for_status()
                data = resp.content

            if seg.key and seg.key.method == "AES-128":
                data = _decrypt_aes128(data, seg, m3u8_url, req_headers, key_cache, key_cache_lock, idx)

            with open(seg_path, "wb") as f:
                f.write(data)
            return idx, seg_path
        except Exception:
            return idx, None

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(download_segment, i, seg): i for i, seg in enumerate(segments)}
        results: dict[int, str | None] = {}

        for future in as_completed(futures):
            idx, path = future.result()
            results[idx] = path
            if path:
                progress.downloaded += 1
                progress.bytes_downloaded += os.path.getsize(path)
            else:
                progress.failed += 1
                failed_segments.append(idx)
            if on_progress:
                on_progress(progress)

    ordered_paths = [results[i] for i in sorted(results.keys()) if results[i]]
    segment_paths = ordered_paths

    if not segment_paths:
        return {"ok": False, "error": "all segments failed"}

    ts_output = str(output) if str(output).endswith(".ts") else str(output) + ".ts"
    merge_segments(segment_paths, ts_output)

    final_output = str(output)
    if not final_output.endswith(".ts"):
        if not try_ffmpeg_remux(ts_output, final_output):
            final_output = ts_output

    _cleanup_tmp(tmp_dir)

    file_size = os.path.getsize(final_output) if os.path.exists(final_output) else 0
    return {
        "ok": True,
        "artifacts": [final_output],
        "size_bytes": file_size,
        "progress": progress.to_agent_dict(),
        "failed_segments": failed_segments,
    }


def _select_variant(playlist, quality: str | None):
    """Select best variant by bandwidth or quality hint."""
    variants = sorted(playlist.playlists, key=lambda p: p.stream_info.bandwidth or 0, reverse=True)
    if not variants:
        return None

    if quality:
        q_lower = quality.lower()
        for v in variants:
            res = v.stream_info.resolution
            if res and f"{res[1]}p" == q_lower:
                return v
            if res and str(res[1]) in q_lower:
                return v

    return variants[0]


def _decrypt_aes128(data: bytes, seg, base_url: str, headers: dict, key_cache: dict, key_lock, seg_idx: int) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key_uri = seg.key.uri
    with key_lock:
        if key_uri not in key_cache:
            key_url = urljoin(base_url, key_uri)
            with httpx.Client(timeout=10) as client:
                resp = client.get(key_url, headers=headers)
                resp.raise_for_status()
                key_cache[key_uri] = resp.content
        key = key_cache[key_uri]
    iv = seg.key.iv
    if iv:
        iv_bytes = bytes.fromhex(iv.replace("0x", "").zfill(32))
    else:
        iv_bytes = seg_idx.to_bytes(16, byteorder="big")

    cipher = Cipher(algorithms.AES(key), modes.CBC(iv_bytes))
    decryptor = cipher.decryptor()
    decrypted = decryptor.update(data) + decryptor.finalize()

    from cryptography.hazmat.primitives.padding import PKCS7

    try:
        unpadder = PKCS7(128).unpadder()
        decrypted = unpadder.update(decrypted) + unpadder.finalize()
    except Exception:
        pass
    return decrypted


def _cleanup_tmp(tmp_dir: str):
    import shutil

    try:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:
        pass
