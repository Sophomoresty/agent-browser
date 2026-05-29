"""DASH download engine — MPD parsing (SegmentTemplate/SegmentList), segment download."""
from __future__ import annotations

import os
import re as _re
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urljoin

import httpx

from agent_browser.media_common import (
    DownloadProgress,
    cookies_to_header,
    ensure_output_dir,
    get_cookies_for_domain,
    merge_segments,
    try_ffmpeg_remux,
)


def _parse_iso_duration(s: str) -> float:
    """Parse ISO 8601 duration (PT1H2M3.4S) to seconds."""
    if not s:
        return 0.0
    m = _re.match(r'P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?', s)
    if not m:
        return 0.0
    days = int(m.group(1) or 0)
    hours = int(m.group(2) or 0)
    minutes = int(m.group(3) or 0)
    seconds = float(m.group(4) or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def download_dash(
    mpd_url: str,
    output_path: str,
    *,
    quality: str | None = None,
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    max_workers: int = 8,
    on_progress: Any = None,
) -> dict[str, Any]:
    """Download DASH stream. Supports SegmentTemplate and SegmentList."""
    output = ensure_output_dir(output_path)

    if cookies is None:
        from urllib.parse import urlparse
        domain = urlparse(mpd_url).netloc
        cookies = get_cookies_for_domain(domain)

    req_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0"}
    if headers:
        req_headers.update(headers)
    if cookies:
        req_headers["Cookie"] = cookies_to_header(cookies)

    try:
        with httpx.Client(timeout=30, follow_redirects=True) as client:
            resp = client.get(mpd_url, headers=req_headers)
            resp.raise_for_status()
            mpd_content = resp.text
    except Exception as exc:
        return {"ok": False, "error": f"MPD fetch failed: {exc}"}

    try:
        segments = _parse_mpd(mpd_content, mpd_url, quality)
    except Exception as exc:
        return {"ok": False, "error": f"MPD parse failed: {exc}. Consider using yt-dlp --cookies-from-browser chrome"}

    if not segments:
        return {"ok": False, "error": "no segments found in MPD"}

    progress = DownloadProgress(total_segments=len(segments))
    progress.start_time = __import__("time").time()

    tmp_dir = tempfile.mkdtemp(prefix="ab_dash_")

    def download_segment(idx: int, seg_url: str) -> tuple[int, str | None]:
        seg_path = os.path.join(tmp_dir, f"seg_{idx:05d}.m4s")
        try:
            with httpx.Client(timeout=30, follow_redirects=True) as client:
                resp = client.get(seg_url, headers=req_headers)
                resp.raise_for_status()
                with open(seg_path, "wb") as f:
                    f.write(resp.content)
            return idx, seg_path
        except Exception:
            return idx, None

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(download_segment, i, url): i for i, url in enumerate(segments)}
        results: dict[int, str | None] = {}

        for future in as_completed(futures):
            idx, path = future.result()
            results[idx] = path
            if path:
                progress.downloaded += 1
                progress.bytes_downloaded += os.path.getsize(path)
            else:
                progress.failed += 1
            if on_progress:
                on_progress(progress)

    ordered_paths = [results[i] for i in sorted(results.keys()) if results[i]]
    if not ordered_paths:
        return {"ok": False, "error": "all segments failed"}

    raw_output = os.path.join(tmp_dir, "merged.m4s")
    merge_segments(ordered_paths, raw_output)

    final_output = str(output)
    if try_ffmpeg_remux(raw_output, final_output):
        pass
    else:
        import shutil
        shutil.copy2(raw_output, final_output)

    import shutil
    shutil.rmtree(tmp_dir, ignore_errors=True)

    file_size = os.path.getsize(final_output) if os.path.exists(final_output) else 0
    return {
        "ok": True,
        "artifacts": [final_output],
        "size_bytes": file_size,
        "progress": progress.to_agent_dict(),
    }


def _parse_mpd(mpd_xml: str, base_url: str, quality: str | None) -> list[str]:
    """Parse MPD and return list of segment URLs for best video representation."""
    root = ET.fromstring(mpd_xml)
    ns = {"mpd": "urn:mpeg:dash:schema:mpd:2011"}

    mpd_duration = _parse_iso_duration(root.get("mediaPresentationDuration", ""))

    for ns_prefix in ["", "mpd:"]:
        periods = root.findall(f".//{ns_prefix}Period", ns if ns_prefix else {})
        if periods:
            break

    if not periods:
        periods = [root]

    period = periods[0]
    adaptation_sets = period.findall(".//{urn:mpeg:dash:schema:mpd:2011}AdaptationSet") or \
                      period.findall(".//AdaptationSet")

    video_sets = [a for a in adaptation_sets
                  if a.get("mimeType", "").startswith("video") or
                  a.get("contentType") == "video"]

    if not video_sets:
        video_sets = adaptation_sets[:1]

    if not video_sets:
        raise ValueError("No AdaptationSet found")

    adaptation = video_sets[0]
    representations = adaptation.findall("{urn:mpeg:dash:schema:mpd:2011}Representation") or \
                      adaptation.findall("Representation")

    if not representations:
        raise ValueError("No Representation found")

    rep = _select_representation(representations, quality)

    segments = _extract_segments(rep, adaptation, base_url, mpd_duration)
    return segments


def _select_representation(representations, quality: str | None):
    """Select best representation by bandwidth."""
    sorted_reps = sorted(representations, key=lambda r: int(r.get("bandwidth", 0)), reverse=True)

    if quality:
        q_lower = quality.lower()
        for r in sorted_reps:
            height = r.get("height", "")
            if f"{height}p" == q_lower or height == q_lower.replace("p", ""):
                return r

    return sorted_reps[0]


def _find_element(parent, *names):
    """Find first matching child element, handling self-closing tags correctly."""
    for name in names:
        el = parent.find(name)
        if el is not None:
            return el
    return None


def _extract_segments(rep, adaptation, base_url: str, mpd_duration: float = 0) -> list[str]:
    """Extract segment URLs from SegmentTemplate or SegmentList."""
    seg_template = _find_element(rep, "{urn:mpeg:dash:schema:mpd:2011}SegmentTemplate", "SegmentTemplate")
    if seg_template is None:
        seg_template = _find_element(adaptation, "{urn:mpeg:dash:schema:mpd:2011}SegmentTemplate", "SegmentTemplate")

    if seg_template is not None:
        return _segments_from_template(seg_template, rep, base_url, mpd_duration)

    seg_list = _find_element(rep, "{urn:mpeg:dash:schema:mpd:2011}SegmentList", "SegmentList")

    if seg_list is not None:
        return _segments_from_list(seg_list, base_url)

    base_url_el = _find_element(rep, "{urn:mpeg:dash:schema:mpd:2011}BaseURL", "BaseURL")
    if base_url_el is not None and base_url_el.text:
        return [urljoin(base_url, base_url_el.text)]

    raise ValueError("No SegmentTemplate or SegmentList found")


def _segments_from_template(template, rep, base_url: str, mpd_duration: float = 0) -> list[str]:
    media_pattern = template.get("media", "")
    init_pattern = template.get("initialization", "")
    start_number = int(template.get("startNumber", "1"))
    timescale = int(template.get("timescale", "1"))
    duration = int(template.get("duration", "0"))

    rep_id = rep.get("id", "1")
    bandwidth = rep.get("bandwidth", "0")

    def fill_template(pattern: str, number: int = 0, time_val: int = 0) -> str:
        url = pattern.replace("$RepresentationID$", rep_id)
        url = url.replace("$Bandwidth$", bandwidth)
        url = url.replace("$Number$", str(number))
        url = url.replace("$Time$", str(time_val))
        import re
        url = re.sub(r'\$Number%(\d+)d\$', lambda m: str(number).zfill(int(m.group(1))), url)
        return url

    segments = []

    if init_pattern:
        segments.append(urljoin(base_url, fill_template(init_pattern)))

    timeline = _find_element(template, "{urn:mpeg:dash:schema:mpd:2011}SegmentTimeline", "SegmentTimeline")

    if timeline is not None:
        t = 0
        num = start_number
        s_elements = timeline.findall("{urn:mpeg:dash:schema:mpd:2011}S")
        if not s_elements:
            s_elements = timeline.findall("S")
        for s_el in s_elements:
            t_attr = s_el.get("t")
            if t_attr:
                t = int(t_attr)
            d = int(s_el.get("d", "0"))
            r = int(s_el.get("r", "0"))
            for _ in range(r + 1):
                url = fill_template(media_pattern, number=num, time_val=t)
                segments.append(urljoin(base_url, url))
                t += d
                num += 1
    elif duration > 0:
        total_seconds = mpd_duration if mpd_duration > 0 else 7200
        total_duration = int(total_seconds * timescale)
        num_segments = total_duration // duration
        for i in range(num_segments):
            url = fill_template(media_pattern, number=start_number + i)
            segments.append(urljoin(base_url, url))

    return segments


def _segments_from_list(seg_list, base_url: str) -> list[str]:
    segments = []
    init = _find_element(seg_list, "{urn:mpeg:dash:schema:mpd:2011}Initialization", "Initialization")
    if init is not None and init.get("sourceURL"):
        segments.append(urljoin(base_url, init.get("sourceURL")))

    seg_urls = seg_list.findall("{urn:mpeg:dash:schema:mpd:2011}SegmentURL")
    if not seg_urls:
        seg_urls = seg_list.findall("SegmentURL")
    for seg_url_el in seg_urls:
        media = seg_url_el.get("media")
        if media:
            segments.append(urljoin(base_url, media))

    return segments
