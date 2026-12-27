#!/usr/bin/env python3
"""Universal video stream, chapter, and subtitle prober for NoteEasy.

Supports:
  1. Bilibili (single video, multi-part ?p=N, collections, AI/CC subtitles, anti-hotlink Referer, local QR cookie cache)
  2. YouTube (chapters, manual & auto captions with rollup deduplication, H.264 stream selection)
  3. University MOOCs & lecture recordings (yt-dlp -> HTML/headless DOM .m3u8/.mp4 sniffing -> --stream-url direct mode)
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    DEFAULT_UA,
    LOCAL_CONFIG_WARNINGS,
    build_jump_url,
    build_video_cache_key,
    configure_stdio_utf8,
    default_headers_for_url,
    detect_platform,
    emit_progress,
    find_chromium_browser,
    find_ffmpeg,
    format_ffmpeg_headers,
    format_timestamp,
    get_bilibili_cookie_path,
    get_job_cache_dir,
    get_logger,
    is_stream_url_fresh,
    parse_time_range,
    safe_slug,
)

_LOG = get_logger("noteeasy.probe")

TOPIC_CUE_PATTERN = re.compile(
    r"(定理|定义|公式|推导|证明|例题|考点|重点|易错|注意|总结|小结|核心|性质|步骤|算法|复杂度|"
    r"第一|第二|第三|第四|接下来|下面我们看|"
    r"\btheorem\b|\bdefinition\b|\bformula\b|\bproof\b|\bexample\b|\bimportant\b|\bkey\b|\bsummary\b|\bstep\s+\d)",
    re.IGNORECASE,
)


def _codec_rank(vcodec: str) -> int:
    vc = (vcodec or "").lower()
    if vc.startswith(("avc", "h264")):
        return 40
    if vc.startswith(("hev", "hvc", "h265")):
        return 25
    if vc.startswith("vp9"):
        return 20
    if vc.startswith("av01"):
        return 10
    return 15


def _protocol_rank(proto: str) -> int:
    p = (proto or "").lower()
    if p in ("https", "http"):
        return 30
    if "m3u8" in p:
        return 20
    if "dash" in p:
        return 10
    return 5


def _height_rank(height: int | None) -> int:
    if not height:
        return 10
    if 900 <= height <= 1150:  # 1080p sweet spot for crisp chalkboard/slide text
        return 50
    if 700 <= height < 900:    # 720p
        return 42
    if 1150 < height <= 1500:  # 1440p
        return 38
    if 460 <= height < 700:    # 480p
        return 25
    if height > 1500:          # 4K (heavier Range GOPs, still usable)
        return 30
    return 12


def pick_best_streams(info: dict) -> tuple[dict | None, dict | None]:
    """Select optimal video stream for fast FFmpeg HTTP Range / HLS seeking, plus lightweight audio stream."""
    formats = info.get("formats") or []
    video_candidates: list[tuple[tuple, dict]] = []
    audio_candidates: list[tuple[tuple, dict]] = []

    for fmt in formats:
        url = fmt.get("url")
        if not url or fmt.get("drm"):
            continue
        vcodec = fmt.get("vcodec") or "none"
        acodec = fmt.get("acodec") or "none"
        proto = fmt.get("protocol") or ""

        if vcodec != "none":
            height = fmt.get("height") or 0
            fps = fmt.get("fps") or 0
            tbr = fmt.get("tbr") or fmt.get("vbr") or 0
            score = (
                _protocol_rank(proto),
                _height_rank(height),
                _codec_rank(vcodec),
                1 if acodec == "none" else 0,  # Pure video DASH stream avoids audio mux overhead
                min(int(fps), 60),
                float(tbr),
            )
            video_candidates.append((score, fmt))

        if acodec != "none" and vcodec == "none":
            abr = fmt.get("abr") or fmt.get("tbr") or 128.0
            # Prefer compact 48-96 kbps audio stream for rapid optional transcription
            compact_penalty = abs(float(abr) - 64.0)
            a_score = (_protocol_rank(proto), -compact_penalty)
            audio_candidates.append((a_score, fmt))

    best_video = max(video_candidates, key=lambda x: x[0])[1] if video_candidates else None
    best_audio = max(audio_candidates, key=lambda x: x[0])[1] if audio_candidates else None

    if not best_video and info.get("url"):
        best_video = {
            "url": info["url"],
            "protocol": info.get("protocol", "https"),
            "height": info.get("height"),
            "width": info.get("width"),
            "vcodec": info.get("vcodec", "unknown"),
            "ext": info.get("ext", "mp4"),
            "http_headers": info.get("http_headers") or {},
        }

    return best_video, best_audio


def _fetch_url_text(
    url: str,
    headers: dict[str, str],
    cookie_file: Path | None = None,
    warnings: list[str] | None = None,
) -> str:
    handlers = []
    if cookie_file and cookie_file.is_file():
        import http.cookiejar

        jar = http.cookiejar.MozillaCookieJar(str(cookie_file))
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
            handlers.append(urllib.request.HTTPCookieProcessor(jar))
        except Exception as exc:
            msg = f"加载 Cookie 文件 ({cookie_file.name}) 失败，将以无 Cookie 方式请求: {exc}"
            _LOG.warning(msg)
            if warnings is not None:
                warnings.append(msg)
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=15) as resp:
        raw = resp.read()
    return raw.decode("utf-8", errors="replace")


def _parse_timecode_str(tc: str) -> float:
    tc = tc.strip().replace(",", ".")
    parts = tc.split(":")
    if len(parts) == 3:
        return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return float(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def parse_subtitle_payload(raw_text: str, ext: str) -> list[dict]:
    """Parse Bilibili JSON/BCC, YouTube JSON3, VTT, or SRT into [{'start': float, 'end': float, 'text': str}]."""
    ext_lower = (ext or "").lower().lstrip(".")
    segments: list[dict] = []

    # 1. JSON-based formats (Bilibili JSON/BCC or YouTube JSON3)
    stripped = raw_text.lstrip()
    if ext_lower in ("json", " json3", "json3", "bcc") or stripped.startswith("{"):
        try:
            data = json.loads(raw_text)
            # Bilibili subtitle format: {"body": [{"from": 1.2, "to": 3.4, "content": "..."}]}
            if isinstance(data.get("body"), list):
                for item in data["body"]:
                    txt = str(item.get("content") or "").strip()
                    if txt:
                        segments.append(
                            {
                                "start": float(item.get("from", 0.0)),
                                "end": float(item.get("to", item.get("from", 0.0))),
                                "text": txt,
                            }
                        )
                return segments
            # YouTube json3 format: {"events": [{"tStartMs": 1200, "dDurationMs": 2000, "segs": [{"utf8": "..."}]}]}
            if isinstance(data.get("events"), list):
                for ev in data["events"]:
                    segs = ev.get("segs") or []
                    txt = "".join(str(s.get("utf8") or "") for s in segs).replace("\n", " ").strip()
                    if txt:
                        start_s = float(ev.get("tStartMs", 0)) / 1000.0
                        dur_s = float(ev.get("dDurationMs", 2000)) / 1000.0
                        segments.append({"start": start_s, "end": start_s + dur_s, "text": txt})
                return segments
        except Exception as exc:
            _LOG.debug("Subtitle JSON parse fell back to VTT/SRT: %s", exc)

    # 2. VTT / SRT text formats
    cleaned_lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    arrow_re = re.compile(
        r"((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{1,3})"
    )
    tag_re = re.compile(r"<[^>]+>")

    i = 0
    n = len(cleaned_lines)
    while i < n:
        m = arrow_re.search(cleaned_lines[i])
        if not m:
            i += 1
            continue
        start_s = _parse_timecode_str(m.group(1))
        end_s = _parse_timecode_str(m.group(2))
        i += 1
        buf: list[str] = []
        while i < n and cleaned_lines[i].strip() and not arrow_re.search(cleaned_lines[i]):
            line = tag_re.sub("", cleaned_lines[i]).strip()
            line = html.unescape(line)
            if line and not line.isdigit():
                buf.append(line)
            i += 1
        txt = " ".join(buf).strip()
        if txt:
            segments.append({"start": start_s, "end": end_s, "text": txt})
    return segments


def clean_and_merge_segments(segments: list[dict], merge_window_sec: float = 10.0) -> list[dict]:
    """Deduplicate rolling auto-captions (e.g. YouTube VTT repeats) and group into natural timed lines."""
    if not segments:
        return []

    deduped: list[dict] = []
    prev_text = ""
    for seg in sorted(segments, key=lambda s: s["start"]):
        txt = re.sub(r"\s+", " ", seg["text"]).strip()
        if not txt or txt == prev_text:
            continue
        # Handle YouTube 2-line rollup where new caption starts with previous caption text
        if prev_text and txt.startswith(prev_text) and len(txt) > len(prev_text):
            delta = txt[len(prev_text) :].strip()
            if delta:
                txt = delta
        prev_text = seg["text"].strip()
        deduped.append({"start": seg["start"], "end": seg["end"], "text": txt})

    merged: list[dict] = []
    for seg in deduped:
        if (
            merged
            and (seg["start"] - merged[-1]["start"] < merge_window_sec)
            and len(merged[-1]["text"]) + len(seg["text"]) < 140
        ):
            sep = " " if re.search(r"[A-Za-z0-9]$", merged[-1]["text"]) else "，"
            merged[-1]["text"] = f"{merged[-1]['text']}{sep}{seg['text']}"
            merged[-1]["end"] = max(merged[-1]["end"], seg["end"])
        else:
            merged.append(dict(seg))
    return merged


def choose_and_download_subtitles(
    info: dict,
    lang_priority: list[str],
    headers: dict[str, str],
    cookie_file: Path | None,
) -> tuple[list[dict], dict | None]:
    """Pick best available human or automatic subtitle track and parse it."""
    manual_subs = info.get("subtitles") or {}
    auto_subs = info.get("automatic_captions") or {}

    def _find_track(pool: dict, source_kind: str) -> tuple[str, dict, str] | None:
        if not pool:
            return None
        # Exact/prefix match along lang_priority
        ordered_keys: list[str] = []
        for pref in lang_priority:
            pref_l = pref.lower()
            for key in pool.keys():
                if key.lower() == pref_l and key not in ordered_keys:
                    ordered_keys.append(key)
            for key in pool.keys():
                if key.lower().startswith(pref_l) and key not in ordered_keys:
                    ordered_keys.append(key)
        for key in pool.keys():
            if key != "danmaku" and key not in ordered_keys:
                ordered_keys.append(key)

        ext_pref = {"json3": 5, "json": 5, "bcc": 5, "srt": 4, "vtt": 3}
        for key in ordered_keys:
            if key.lower() == "danmaku":
                continue
            tracks = [t for t in (pool.get(key) or []) if t.get("url")]
            if not tracks:
                continue
            best_t = max(tracks, key=lambda t: ext_pref.get((t.get("ext") or "").lower(), 1))
            return key, best_t, source_kind
        return None

    picked = _find_track(manual_subs, "manual") or _find_track(auto_subs, "auto")
    if not picked:
        return [], None

    lang_code, track, source_kind = picked
    sub_url = track["url"]
    if sub_url.startswith("//"):
        sub_url = "https:" + sub_url

    raw = _fetch_url_text(sub_url, headers=headers, cookie_file=cookie_file)
    parsed = parse_subtitle_payload(raw, track.get("ext") or "vtt")
    merged = clean_and_merge_segments(parsed)
    meta = {
        "language": lang_code,
        "source": source_kind,
        "ext": track.get("ext"),
        "raw_count": len(parsed),
        "merged_count": len(merged),
    }
    return merged, meta


def generate_transcript_digest(
    transcript: list[dict],
    chapters: list[dict],
    duration_sec: float,
    title: str,
) -> str:
    """Compress long lecture transcripts into a structured, token-efficient cue digest with line ranges."""
    if not transcript:
        return ""

    out: list[str] = [
        f"# 字幕结构化速览（{title}）",
        f"- 原始字幕行数：{len(transcript)} 行 | 视频时长：{format_timestamp(duration_sec) if duration_sec else '未知'}",
        "- 用途：长课优先读本摘要定位章节与关键时间戳，按需再用行号 (`L起-L止`) 精读 `transcript.txt` 局部原文。\n",
    ]

    # Build time windows from chapters if present, otherwise adaptive 4-minute windows
    windows: list[tuple[str, float, float]] = []
    if chapters:
        for ch in chapters:
            windows.append((ch.get("title") or "未命名章节", float(ch["start_time"]), float(ch["end_time"])))
    else:
        total_d = max(duration_sec, transcript[-1]["end"] if transcript else 0.0)
        step = 240.0 if total_d >= 1800 else 180.0
        cur = 0.0
        idx = 1
        while cur < total_d:
            nxt = min(total_d + 1.0, cur + step)
            windows.append((f"片段 {idx}", cur, nxt))
            cur = nxt
            idx += 1

    for w_title, st, et in windows:
        bucket: list[tuple[int, dict]] = [
            (line_no, seg)
            for line_no, seg in enumerate(transcript, start=1)
            if st <= seg["start"] < et
        ]
        if not bucket:
            continue
        l_start, l_end = bucket[0][0], bucket[-1][0]
        out.append(f"## [{format_timestamp(st)} - {format_timestamp(et)}] {w_title} (`L{l_start}-L{l_end}`)")
        picked: list[tuple[int, dict]] = [bucket[0]]
        for ln, seg in bucket[1:]:
            if TOPIC_CUE_PATTERN.search(seg["text"]):
                picked.append((ln, seg))
            if len(picked) >= 5:
                break
        if len(picked) == 1 and len(bucket) > 2:
            picked.append(bucket[len(bucket) // 2])
        for ln, seg in picked:
            out.append(f"- `L{ln}` [{format_timestamp(seg['start'])}] {seg['text'][:110]}")
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def suggest_candidate_timestamps(
    duration_sec: float,
    chapters: list[dict],
    transcript: list[dict],
    max_candidates: int = 12,
) -> list[dict]:
    """Generate high-signal candidate timestamps from chapters and cue words in transcript."""
    candidates: list[dict] = []

    for ch in chapters:
        st = float(ch.get("start_time", 0.0))
        et = float(ch.get("end_time", st + 30.0))
        # Aim 35% into a chapter or +15s after chapter start so slide/board content is visible rather than title card
        sample_ts = min(et - 2.0, st + min(25.0, max(6.0, (et - st) * 0.35)))
        candidates.append(
            {
                "timestamp_sec": round(max(1.0, sample_ts), 1),
                "timestamp_label": format_timestamp(sample_ts),
                "reason": f"章节关键点: {ch.get('title', '')}",
            }
        )

    for seg in transcript:
        if TOPIC_CUE_PATTERN.search(seg["text"]):
            # Offset +4s so chalkboard writing / slide transition has settled
            ts = min(max(1.0, duration_sec - 2.0) if duration_sec else seg["end"], seg["start"] + 4.0)
            candidates.append(
                {
                    "timestamp_sec": round(ts, 1),
                    "timestamp_label": format_timestamp(ts),
                    "reason": f"语义线索: {seg['text'][:48]}",
                }
            )

    # Deduplicate candidates within 25s of each other
    filtered: list[dict] = []
    for item in sorted(candidates, key=lambda c: c["timestamp_sec"]):
        if not filtered or abs(item["timestamp_sec"] - filtered[-1]["timestamp_sec"]) >= 25.0:
            filtered.append(item)

    if len(filtered) > max_candidates:
        step = len(filtered) / max_candidates
        filtered = [filtered[int(i * step)] for i in range(max_candidates)]

    return filtered


def probe_stream_with_ffmpeg(stream_url: str, headers: dict[str, str]) -> dict:
    """Inspect duration and video resolution of a direct .mp4 / .m3u8 URL via FFmpeg header read (<2s)."""
    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        return {}
    cmd = [ffmpeg_bin, "-hide_banner"]
    hdr_str = format_ffmpeg_headers(headers)
    if hdr_str and stream_url.startswith(("http://", "https://")):
        cmd.extend(["-headers", hdr_str])
    cmd.extend(["-i", stream_url])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        stderr = proc.stderr or ""
    except Exception as exc:
        msg = f"FFmpeg 探测流元信息失败: {exc}"
        _LOG.warning(msg)
        return {"probe_warning": msg}

    info: dict = {}
    dur_m = re.search(r"Duration:\s*(\d{2}):(\d{2}):(\d{2}(?:\.\d+)?)", stderr)
    if dur_m:
        info["duration_sec"] = (
            int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3))
        )
    res_m = re.search(r"Video:\s*([^,\s]+)[^,]*,[^,]*,\s*(\d{2,5})x(\d{2,5})", stderr)
    if res_m:
        info["vcodec"] = res_m.group(1)
        info["width"] = int(res_m.group(2))
        info["height"] = int(res_m.group(3))
    if "SAMPLE-AES" in stderr or "drm" in stderr.lower():
        info["drm_detected"] = True
    return info


def sniff_mooc_media_from_page(url: str, headers: dict[str, str], cookie_file: Path | None) -> tuple[str | None, str | None]:
    """Fallback media URL sniffer for campus lecture capture pages (static HTML + headless Chromium DOM)."""
    media_re = re.compile(
        r"""(https?://[^\s"'<>\\]+?\.(?:m3u8|mp4)(?:\?[^\s"'<>\\]*)?)""",
        re.IGNORECASE,
    )
    title_re = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

    html_sources: list[str] = []
    try:
        html_sources.append(_fetch_url_text(url, headers=headers, cookie_file=cookie_file))
    except Exception as exc:
        _LOG.warning("静态 HTML 抓取失败 (%s): %s", url, exc)

    # If static HTML didn't expose media URL, try local Chromium headless DOM dump (for JS-rendered video tags)
    if not any(media_re.search(src) for src in html_sources):
        browser = find_chromium_browser()
        if browser:
            try:
                proc = subprocess.run(
                    [
                        browser,
                        "--headless",
                        "--disable-gpu",
                        "--no-sandbox",
                        "--virtual-time-budget=5000",
                        "--dump-dom",
                        url,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=18,
                )
                if proc.stdout:
                    html_sources.append(proc.stdout)
            except Exception as exc:
                _LOG.warning("Chromium Headless DOM 嗅探失败 (%s): %s", url, exc)

    page_title: str | None = None
    for raw_html in html_sources:
        unescaped = raw_html.replace(r"\/", "/")
        if not page_title:
            tm = title_re.search(unescaped)
            if tm:
                page_title = html.unescape(re.sub(r"\s+", " ", tm.group(1))).strip()
        matches = media_re.findall(unescaped)
        if matches:
            # Prefer m3u8/mp4 URLs that don't look like tiny preview ads
            ranked = sorted(
                matches,
                key=lambda u: (1 if "1080" in u or "720" in u or "hd" in u.lower() else 0, len(u)),
                reverse=True,
            )
            return html.unescape(ranked[0]), page_title
    return None, page_title


def list_episodes_with_ytdlp(url: str, cookie_file: Path | None) -> dict:
    """Quickly list all parts/episodes of a Bilibili multi-part video (?p=1..N) or YouTube playlist (<1s)."""
    # Fast path for Bilibili BV multi-part courses: official view API returns exact part titles & durations in ~0.2s
    bvid_match = re.search(r"(BV[0-9A-Za-z]{10})", url)
    if bvid_match and detect_platform(url) == "bilibili":
        bvid = bvid_match.group(1)
        try:
            api_url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
            raw = _fetch_url_text(api_url, headers=default_headers_for_url(url), cookie_file=cookie_file)
            payload = json.loads(raw)
            data = payload.get("data") or {}
            pages = data.get("pages") or []
            if payload.get("code") == 0 and pages:
                base_bili = f"https://www.bilibili.com/video/{bvid}"
                episodes = []
                for p_item in pages:
                    p_idx = int(p_item.get("page") or (len(episodes) + 1))
                    dur = float(p_item.get("duration") or 0.0)
                    episodes.append(
                        {
                            "page": p_idx,
                            "title": p_item.get("part") or f"P{p_idx}",
                            "duration_sec": dur,
                            "duration_label": format_timestamp(dur) if dur else "未知",
                            "url": f"{base_bili}?p={p_idx}",
                        }
                    )
                return {
                    "ok": True,
                    "is_multipart": len(episodes) > 1,
                    "series_title": data.get("title") or bvid,
                    "uploader": (data.get("owner") or {}).get("name") or "",
                    "episode_count": len(episodes),
                    "episodes": episodes,
                }
        except Exception as exc:
            _LOG.warning("B站官方分P接口快路径失败，回退 yt-dlp: %s", exc)

    import yt_dlp

    ydl_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "noplaylist": False,
    }
    if cookie_file and cookie_file.is_file():
        ydl_opts["cookiefile"] = str(cookie_file)

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    entries_raw = info.get("entries") if isinstance(info, dict) else None
    if not entries_raw:
        dur = float((info or {}).get("duration") or 0.0)
        return {
            "ok": True,
            "is_multipart": False,
            "series_title": (info or {}).get("title") or "",
            "episode_count": 1,
            "episodes": [
                {
                    "page": 1,
                    "title": (info or {}).get("title") or "",
                    "duration_sec": dur,
                    "duration_label": format_timestamp(dur) if dur else "未知",
                    "url": (info or {}).get("webpage_url") or url,
                }
            ],
        }

    episodes: list[dict] = []
    for idx, entry in enumerate(entries_raw, start=1):
        if not entry:
            continue
        dur = float(entry.get("duration") or 0.0)
        ep_url = entry.get("url") or entry.get("webpage_url") or f"{url.split('?')[0]}?p={idx}"
        episodes.append(
            {
                "page": idx,
                "title": entry.get("title") or f"P{idx}",
                "duration_sec": dur,
                "duration_label": format_timestamp(dur) if dur else "未知",
                "url": ep_url,
            }
        )
    return {
        "ok": True,
        "is_multipart": len(episodes) > 1,
        "series_title": info.get("title") or "",
        "episode_count": len(episodes),
        "episodes": episodes,
    }


def extract_with_ytdlp(
    url: str,
    page_num: int | None,
    cookie_file: Path | None,
    cookies_from_browser: str | None,
) -> tuple[dict | None, list[str]]:
    import yt_dlp

    warnings: list[str] = []

    def _run_once(use_browser: str | None, use_cookiefile: Path | None) -> dict:
        ydl_opts: dict = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "writesubtitles": False,
            "extract_flat": False,
            "noplaylist": True,
        }
        if page_num is not None:
            ydl_opts["noplaylist"] = False
            ydl_opts["playlist_items"] = str(page_num)
        if use_cookiefile and use_cookiefile.is_file():
            ydl_opts["cookiefile"] = str(use_cookiefile)
        if use_browser:
            ydl_opts["cookiesfrombrowser"] = (use_browser,)

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if info and "entries" in info:
            entries = [e for e in (info.get("entries") or []) if e]
            if not entries:
                raise RuntimeError("Playlist/multi-part video returned zero entries")
            info = entries[0]
        return info

    try:
        return _run_once(cookies_from_browser, cookie_file), warnings
    except Exception as exc:
        err_msg = str(exc)
        # Gracefully recover from Windows Chrome/Edge v20 App-Bound Encryption DPAPI error
        if cookies_from_browser and (
            "dpapi" in err_msg.lower()
            or "decrypt" in err_msg.lower()
            or "database is locked" in err_msg.lower()
            or "cookie" in err_msg.lower()
        ):
            warnings.append(
                f"浏览器 ({cookies_from_browser}) Cookie 受系统加密锁保护无法直接读取，已自动降级免浏览器 Cookie 模式"
                "（如需 B站 1080P 与 AI 字幕，可运行 scripts/auth_bilibili.py 扫码缓存会话）。"
            )
            try:
                return _run_once(None, cookie_file), warnings
            except Exception as exc2:
                warnings.append(f"yt-dlp 降级解析失败: {exc2}")
                return None, warnings
        warnings.append(f"yt-dlp 未直接命中该页面: {err_msg}")
        return None, warnings


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="Probe online video stream, chapters, and subtitles")
    parser.add_argument("--url", help="Webpage URL (Bilibili, YouTube, MOOC, or direct media URL)")
    parser.add_argument(
        "--stream-url",
        help="Direct .mp4 / .m3u8 media stream URL (optional override for SPA MOOCs)",
    )
    parser.add_argument("--title", help="Optional custom course title")
    parser.add_argument("--referer", help="Optional custom HTTP Referer header")
    parser.add_argument("--page", type=int, help="1-based episode/part number for multi-part videos (?p=N)")
    parser.add_argument(
        "--range",
        dest="time_range",
        help="Optional lecture time slice to process (e.g. '10:00-25:00' or '600-1500')",
    )
    parser.add_argument(
        "--list-pages",
        action="store_true",
        help="List all episodes/parts of a Bilibili multi-part video or YouTube playlist and exit",
    )
    parser.add_argument(
        "--auto-asr",
        action="store_true",
        help="When video has no subtitles, automatically stream compact audio and run speech-to-text (ASR)",
    )
    parser.add_argument(
        "--asr-provider",
        default="auto",
        choices=["auto", "siliconflow", "groq", "openai", "local"],
        help="ASR backend when --auto-asr is set (default: auto)",
    )
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="Bypass cached probe.json & transcript.txt and re-fetch fresh stream/subtitles",
    )
    parser.add_argument("--cookies", help="Path to Netscape cookies.txt")
    parser.add_argument(
        "--cookies-from-browser",
        choices=["firefox", "edge", "chrome", "safari", "brave", "chromium"],
        help="Attempt loading cookies from local browser",
    )
    parser.add_argument(
        "--sub-langs",
        default="zh-Hans,zh-CN,zh,ai-zh,zh-TW,en,en-orig,en-US",
        help="Comma-separated subtitle language priority",
    )
    parser.add_argument("--out-dir", help="Output working directory for probe.json & transcript.txt")
    args = parser.parse_args()

    if not args.url and not args.stream_url:
        parser.error("Must provide --url or --stream-url")

    primary_url = args.url or args.stream_url
    platform_kind = detect_platform(primary_url)

    # Auto-attach cached Bilibili QR session cookie if present
    cookie_file: Path | None = Path(args.cookies).resolve() if args.cookies else None
    if cookie_file is None and platform_kind == "bilibili":
        auto_bili = get_bilibili_cookie_path()
        if auto_bili.is_file():
            cookie_file = auto_bili

    if args.list_pages:
        ep_report = list_episodes_with_ytdlp(primary_url, cookie_file=cookie_file)
        if args.out_dir:
            od = Path(args.out_dir).resolve()
            od.mkdir(parents=True, exist_ok=True)
            (od / "episodes.json").write_text(json.dumps(ep_report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(ep_report, ensure_ascii=False, indent=2))
        return 0

    # Auto-detect p=N from Bilibili URL if --page not explicitly passed
    page_num = args.page
    if page_num is None and args.url and platform_kind == "bilibili":
        qs = dict(parse_qsl(urlparse(args.url).query))
        if qs.get("p", "").isdigit():
            page_num = int(qs["p"])

    parsed_range = parse_time_range(args.time_range)
    out_dir = (
        Path(args.out_dir).resolve()
        if args.out_dir
        else get_job_cache_dir(primary_url, page=page_num, time_range=parsed_range)
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_key = build_video_cache_key(primary_url, page=page_num, time_range=parsed_range)
    emit_progress("probe", 0, 1, f"开始解析 {cache_key}")

    # Staged Cache Checkpoint Check:
    # 1) If cached probe.json has a still-fresh signed stream_url, return instantaneously (<0.02s).
    # 2) If stream_url expired (e.g. >2h old Bilibili deadline), refresh stream_url ONLY while reusing cached transcript.txt!
    probe_file = out_dir / "probe.json"
    cached_probe: dict | None = None
    cached_transcript_file = out_dir / "transcript.txt"
    warnings: list[str] = list(LOCAL_CONFIG_WARNINGS)

    if probe_file.is_file() and not args.force_refresh:
        try:
            cand = json.loads(probe_file.read_text(encoding="utf-8"))
            if cand.get("ok") and cand.get("cache_key", cache_key) == cache_key:
                cached_probe = cand
        except Exception as exc:
            msg = f"读取缓存 probe.json 失败，将重新探测: {exc}"
            _LOG.warning(msg)
            warnings.append(msg)
            cached_probe = None

    if (
        cached_probe is not None
        and is_stream_url_fresh(cached_probe)
        and (cached_probe.get("has_subtitles") or not args.auto_asr)
    ):
        cached_probe["cache_hit"] = "full"
        summary = {k: v for k, v in cached_probe.items() if k not in ("stream_url", "audio_stream_url", "http_headers")}
        summary["probe_json_path"] = str(probe_file)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    base_headers = default_headers_for_url(primary_url, referer_override=args.referer)

    info: dict | None = None
    if args.url and not args.stream_url and platform_kind != "direct_media":
        info, ydl_warnings = extract_with_ytdlp(
            args.url,
            page_num=page_num,
            cookie_file=cookie_file,
            cookies_from_browser=args.cookies_from_browser,
        )
        warnings.extend(ydl_warnings)

    stream_url = args.stream_url
    audio_stream_url: str | None = None
    stream_meta: dict = {}
    chapters: list[dict] = []
    transcript: list[dict] = []
    sub_meta: dict | None = None
    title = args.title or ""
    uploader = ""
    duration_sec = 0.0
    webpage_url = args.url or args.stream_url or ""

    if info:
        if info.get("drm"):
            err_payload = {
                "ok": False,
                "error": "DRM_PROTECTED",
                "message": "检测到该视频受商业 DRM 硬件级加密保护，NoteEasy 不支持破解受保护的加密流。",
            }
            (out_dir / "probe.json").write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
            return 3

        title = args.title or info.get("title") or "未命名课程视频"
        uploader = info.get("uploader") or info.get("channel") or ""
        duration_sec = float(info.get("duration") or 0.0)
        webpage_url = info.get("webpage_url") or webpage_url

        best_v, best_a = pick_best_streams(info)
        if not best_v:
            err_payload = {
                "ok": False,
                "error": "NO_PLAYABLE_STREAM",
                "message": "未找到可远程抽帧的视频流（可能需要登录权限或视频不可用）。",
                "warnings": warnings,
            }
            (out_dir / "probe.json").write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
            return 2

        stream_url = best_v["url"]
        if best_a:
            audio_stream_url = best_a.get("url")

        merged_headers = dict(base_headers)
        for k, v in (info.get("http_headers") or {}).items():
            merged_headers[k] = v
        for k, v in (best_v.get("http_headers") or {}).items():
            merged_headers[k] = v
        if platform_kind == "bilibili":
            merged_headers["Referer"] = "https://www.bilibili.com/"
        base_headers = merged_headers

        stream_meta = {
            "format_id": best_v.get("format_id"),
            "ext": best_v.get("ext"),
            "protocol": best_v.get("protocol"),
            "width": best_v.get("width"),
            "height": best_v.get("height"),
            "vcodec": best_v.get("vcodec"),
            "fps": best_v.get("fps"),
        }

        for ch in info.get("chapters") or []:
            chapters.append(
                {
                    "title": ch.get("title") or "",
                    "start_time": float(ch.get("start_time") or 0.0),
                    "end_time": float(ch.get("end_time") or 0.0),
                }
            )

        lang_list = [s.strip() for s in args.sub_langs.split(",") if s.strip()]
        try:
            transcript, sub_meta = choose_and_download_subtitles(
                info,
                lang_priority=lang_list,
                headers=base_headers,
                cookie_file=cookie_file,
            )
        except Exception as exc:
            warnings.append(f"字幕拉取失败，将自动启用无字幕视觉翻页抽帧兜底: {exc}")

        if (
            platform_kind == "bilibili"
            and (best_v.get("height") or 0) <= 480
            and not transcript
            and (not cookie_file or not cookie_file.is_file())
        ):
            warnings.append(
                "当前处于 B站未登录访客模式（画质上限 360P/480P 且无法读取 AI 字幕）。"
                "建议运行 scripts/auth_bilibili.py 扫码一次解锁 1080P 高清板书与官方 AI 字幕。"
            )
    else:
        # Tier 2 & Tier 3 fallback: direct media URL or campus MOOC page sniffing
        if not stream_url and platform_kind == "direct_media":
            stream_url = args.url

        if not stream_url and args.url:
            sniffed_url, sniffed_title = sniff_mooc_media_from_page(
                args.url, headers=base_headers, cookie_file=cookie_file
            )
            if sniffed_title and not title:
                title = sniffed_title
            stream_url = sniffed_url

        if not stream_url:
            err_payload = {
                "ok": False,
                "error": "DYNAMIC_SPA_STREAM_NEEDS_BROWSER",
                "platform": platform_kind,
                "webpage_url": webpage_url,
                "message": (
                    "该页面为动态加密/登录态慕课播放器（如中国大学MOOC/学堂在线/超星），静态解析未直接暴露流地址。"
                    "请由宿主 Agent 使用 Browser 工具打开页面获取真实 .m3u8/.mp4 地址后通过 --stream-url 传入。"
                ),
                "warnings": warnings,
            }
            (out_dir / "probe.json").write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
            return 2

        ff_probe = probe_stream_with_ffmpeg(stream_url, headers=base_headers)
        if ff_probe.get("probe_warning"):
            warnings.append(ff_probe["probe_warning"])
        if ff_probe.get("drm_detected"):
            err_payload = {
                "ok": False,
                "error": "DRM_PROTECTED",
                "message": "检测到该媒体流受 SAMPLE-AES / DRM 加密保护，无法直接抽帧。",
            }
            (out_dir / "probe.json").write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
            return 3

        duration_sec = float(ff_probe.get("duration_sec") or 0.0)
        title = title or safe_slug(Path(urlparse(stream_url).path).stem) or "慕课录播课程"
        is_hls = ".m3u8" in stream_url.lower()
        stream_meta = {
            "format_id": "direct_hls" if is_hls else "direct_mp4",
            "ext": "m3u8" if is_hls else "mp4",
            "protocol": "m3u8_native" if is_hls else "https",
            "width": ff_probe.get("width"),
            "height": ff_probe.get("height"),
            "vcodec": ff_probe.get("vcodec", "unknown"),
        }

    # Reuse cached immutable transcript.txt if stream_url merely expired (avoids re-running subtitles or ASR!)
    cache_hit_status = "miss"
    if not transcript and not args.force_refresh and cached_transcript_file.is_file() and cached_transcript_file.stat().st_size > 20:
        reused_lines = cached_transcript_file.read_text(encoding="utf-8", errors="replace").splitlines()
        line_re = re.compile(r"^\[(\d{2}:\d{2}(?::\d{2})?)\]\s*(.+)$")
        for ln in reused_lines:
            m = line_re.match(ln.strip())
            if m:
                st_s = _parse_timecode_str(m.group(1))
                transcript.append({"start": st_s, "end": st_s + 5.0, "text": m.group(2).strip()})
        if transcript:
            sub_meta = (cached_probe or {}).get("subtitle_meta") or {"source": "cached_transcript", "merged_count": len(transcript)}
            cache_hit_status = "transcript_reused_stream_refreshed"

    if not transcript and args.auto_asr and (audio_stream_url or stream_url):
        try:
            from transcribe_helper import transcribe_remote_audio

            asr_segs, asr_engine = transcribe_remote_audio(
                audio_stream_url or stream_url,
                headers=base_headers,
                provider=args.asr_provider,
            )
            if asr_segs:
                transcript = clean_and_merge_segments(asr_segs)
                sub_meta = {"language": "auto", "source": asr_engine, "merged_count": len(transcript)}
            else:
                warnings.append("未检测到可用的 ASR 语音转写后端（运行 scripts/doctor.py 查看一键安装命令或配置 SILICONFLOW_API_KEY）。")
        except Exception as exc:
            warnings.append(f"自动语音转写失败，回退视觉抽帧模式: {exc}")

    # Apply --range START-END slice to transcript and chapters so long lectures stay tightly scoped
    if parsed_range:
        r_start, r_end = parsed_range
        if duration_sec > 0:
            r_end = min(r_end, duration_sec)
            parsed_range = (r_start, r_end)
        if transcript:
            transcript = [s for s in transcript if r_start <= s["start"] <= r_end]
        if chapters:
            chapters = [c for c in chapters if c["end_time"] >= r_start and c["start_time"] <= r_end]

    transcript_path: str | None = None
    transcript_digest_path: str | None = None
    if transcript:
        t_file = out_dir / "transcript.txt"
        lines = [f"[{format_timestamp(seg['start'])}] {seg['text']}" for seg in transcript]
        t_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        transcript_path = str(t_file)

        if len(transcript) > 60:
            digest_text = generate_transcript_digest(transcript, chapters, duration_sec, title)
            d_file = out_dir / "transcript_digest.md"
            d_file.write_text(digest_text, encoding="utf-8")
            transcript_digest_path = str(d_file)

    candidates = suggest_candidate_timestamps(duration_sec, chapters, transcript)
    if parsed_range:
        candidates = [c for c in candidates if parsed_range[0] <= c["timestamp_sec"] <= parsed_range[1]]
    for c in candidates:
        c["jump_url"] = build_jump_url(webpage_url, c["timestamp_sec"])

    emit_progress("probe", 1, 1, f"完成 ({title[:28]})")
    is_hls_proto = "m3u8" in (stream_meta.get("protocol") or "").lower() or ".m3u8" in (stream_url or "").lower()
    result = {
        "ok": True,
        "cache_key": cache_key,
        "cache_hit": cache_hit_status,
        "probed_at": int(time.time()),
        "time_range": list(parsed_range) if parsed_range else None,
        "title": title,
        "slug": safe_slug(title),
        "platform": platform_kind,
        "uploader": uploader,
        "duration_sec": round(duration_sec, 2),
        "duration_label": format_timestamp(duration_sec) if duration_sec else "未知",
        "webpage_url": webpage_url,
        "stream_url": stream_url,
        "audio_stream_url": audio_stream_url,
        "seek_mechanism": "hls_segment_seek" if is_hls_proto else "ffmpeg_http_range",
        "stream_meta": stream_meta,
        "http_headers": base_headers,
        "has_subtitles": bool(transcript),
        "subtitle_meta": sub_meta,
        "transcript_path": transcript_path,
        "transcript_digest_path": transcript_digest_path,
        "transcript_line_count": len(transcript),
        "recommended_transcript_file": transcript_digest_path or transcript_path,
        "chapters": chapters,
        "candidate_timestamps": candidates,
        "recommended_extraction_mode": "targeted" if (transcript or chapters) else "discover",
        "warnings": warnings,
    }

    probe_file = out_dir / "probe.json"
    probe_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # Print compact summary to stdout (omitting the giant signed stream_url noise if needed, while keeping key fields)
    summary = {k: v for k, v in result.items() if k not in ("stream_url", "audio_stream_url", "http_headers")}
    summary["probe_json_path"] = str(probe_file)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
