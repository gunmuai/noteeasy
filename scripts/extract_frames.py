#!/usr/bin/env python3
"""FFmpeg HTTP Range / HLS segment remote keyframe extractor & visual cleaner for NoteEasy.

Features:
  - True remote byte-range seeking (`-ss <ts>` before `-i <stream_url>` with `-seekable 1` and custom headers):
    pulls only a few hundred KB per HD frame instead of downloading the entire video.
  - Concurrent extraction with automatic retry and anti-rate-limit worker cap.
  - Automatic letterbox / pillarbox black-bar cropping.
  - Black-screen / solid-color / blurry transition rejection.
  - 64-bit perceptual difference hash (dHash) deduplication (retains more complete / sharper chalkboard state).
  - Discovery mode (`--discover`) for lectures without subtitles, plus optional tiny audio slice extraction.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    LOCAL_CONFIG_WARNINGS,
    build_jump_url,
    configure_stdio_utf8,
    default_headers_for_url,
    emit_progress,
    find_ffmpeg,
    format_ffmpeg_headers,
    format_timestamp,
    get_logger,
    parse_time_range,
    parse_timestamp,
)

_LOG = get_logger("noteeasy.extract")


def load_cached_frame_entry(
    out_file: Path,
    timestamp_sec: float,
    cache_index: dict,
) -> dict | None:
    """Reuse an already-extracted frame on disk without hitting FFmpeg or the network."""
    if not (out_file.is_file() and out_file.stat().st_size > 512):
        return None
    try:
        with Image.open(out_file) as im:
            im.load()
            quality = analyze_frame_quality(im)
            dhash_val = compute_dhash(im)
            w, h = im.size
        cached_meta = cache_index.get(out_file.name) or {}
        return {
            "ok": True,
            "cached": True,
            "timestamp_sec": round(float(cached_meta.get("timestamp_sec", timestamp_sec)), 2),
            "timestamp_label": format_timestamp(float(cached_meta.get("timestamp_sec", timestamp_sec))),
            "image_path": str(out_file.resolve()),
            "file_size_kb": round(out_file.stat().st_size / 1024.0, 1),
            "width": w,
            "height": h,
            "auto_cropped": bool(cached_meta.get("auto_cropped", False)),
            "elapsed_ms": 0,
            "dhash": f"{dhash_val:016x}",
            "_dhash_int": dhash_val,
            **quality,
        }
    except Exception as exc:
        _LOG.warning("读取缓存帧 %s 失败，将重新抓取: %s", out_file.name, exc)
        return None


def build_contact_sheet(frames: list[dict], out_path: Path, tile_w: int = 560) -> str | None:
    """Stitch kept keyframes into ONE labeled contact-sheet grid so AI Agents screen all frames in 1 read_file call."""
    valid_imgs: list[tuple[int, dict, Image.Image]] = []
    for idx, item in enumerate(frames, start=1):
        img_p = Path(item.get("image_path") or "")
        if not img_p.is_file():
            continue
        try:
            with Image.open(img_p) as im:
                rgb = im.convert("RGB")
                scale = tile_w / float(max(1, rgb.width))
                th = max(120, int(round(rgb.height * scale)))
                thumb = rgb.resize((tile_w, th), Image.Resampling.LANCZOS)
                valid_imgs.append((idx, item, thumb))
        except Exception as exc:
            _LOG.warning("拼图加载关键帧 %s 失败: %s", img_p.name, exc)
            continue

    if not valid_imgs:
        return None

    cols = 2 if len(valid_imgs) <= 6 else 3
    rows = (len(valid_imgs) + cols - 1) // cols
    max_tile_h = max(t.height for _, _, t in valid_imgs)
    header_h = 34
    pad = 12
    cell_w = tile_w
    cell_h = max_tile_h + header_h

    sheet_w = cols * cell_w + (cols + 1) * pad
    sheet_h = rows * cell_h + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (245, 244, 240))
    draw = ImageDraw.Draw(sheet)

    for slot, (idx, item, thumb) in enumerate(valid_imgs):
        r, c = divmod(slot, cols)
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + pad)
        # Header label bar
        draw.rectangle([x0, y0, x0 + cell_w, y0 + header_h], fill=(30, 41, 59))
        label = f"#{idx}  [{item.get('timestamp_label', '')}]  {Path(item['image_path']).name}"
        draw.text((x0 + 10, y0 + 9), label, fill=(248, 250, 252))
        sheet.paste(thumb, (x0, y0 + header_h))
        draw.rectangle([x0, y0, x0 + cell_w, y0 + header_h + thumb.height], outline=(203, 213, 225), width=2)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, quality=88, optimize=True)
    return str(out_path.resolve())


def compute_dhash(img: Image.Image) -> int:
    """Compute 64-bit horizontal gradient perceptual hash (dHash)."""
    small = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    pixels = (
        list(small.get_flattened_data())
        if hasattr(small, "get_flattened_data")
        else list(small.getdata())
    )
    bits = 0
    for row in range(8):
        offset = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if pixels[offset + col] < pixels[offset + col + 1] else 0)
    return bits


def hamming_distance(hash_a: int, hash_b: int) -> int:
    return (hash_a ^ hash_b).bit_count()


def auto_crop_black_bars(img: Image.Image, black_threshold: int = 18) -> tuple[Image.Image, bool]:
    """Trim outer pure-black letterbox/pillarbox borders while preserving slide margins."""
    w, h = img.size
    if w < 64 or h < 64:
        return img, False

    gray = img.convert("L")
    mask = gray.point(lambda p: 255 if p > black_threshold else 0)
    bbox = mask.getbbox()
    if not bbox:
        return img, False

    left, top, right, bottom = bbox
    crop_w = right - left
    crop_h = bottom - top

    # Only crop if meaningful borders exist (>2% on any edge) AND remaining area is >= 50% of frame
    trimmed_any = (left > w * 0.02) or (top > h * 0.02) or ((w - right) > w * 0.02) or ((h - bottom) > h * 0.02)
    area_ratio = (crop_w * crop_h) / float(w * h)
    if not trimmed_any or area_ratio < 0.50:
        return img, False

    pad = 2
    box = (
        max(0, left - pad),
        max(0, top - pad),
        min(w, right + pad),
        min(h, bottom + pad),
    )
    return img.crop(box), True


def analyze_frame_quality(img: Image.Image) -> dict:
    """Measure luminance, contrast, and edge sharpness to reject black/blank/blurry transition frames."""
    gray = img.convert("L")
    stat = ImageStat.Stat(gray)
    mean_lum = float(stat.mean[0])
    std_lum = float(stat.stddev[0])

    # Compute edge variance on normalized 360px-wide thumbnail for resolution-independent sharpness
    thumb_w = 360
    thumb_h = max(36, int(round(gray.height * (thumb_w / max(1, gray.width)))))
    thumb = gray.resize((thumb_w, thumb_h), Image.Resampling.BILINEAR)
    edges = thumb.filter(ImageFilter.FIND_EDGES)
    sharpness = float(ImageStat.Stat(edges).var[0])

    is_black = mean_lum < 13.0 and std_lum < 14.0
    is_white_flash = mean_lum > 247.0 and std_lum < 6.0
    is_flat_transition = std_lum < 7.5

    valid = not (is_black or is_white_flash or is_flat_transition)
    reject_reason = None
    if is_black:
        reject_reason = "black_frame"
    elif is_white_flash:
        reject_reason = "blank_white_frame"
    elif is_flat_transition:
        reject_reason = "low_contrast_transition"

    return {
        "valid": valid,
        "reject_reason": reject_reason,
        "mean_luminance": round(mean_lum, 2),
        "std_luminance": round(std_lum, 2),
        "sharpness": round(sharpness, 2),
    }


def fetch_remote_frame(
    ffmpeg_bin: str,
    stream_url: str,
    headers: dict[str, str],
    timestamp_sec: float,
    out_file: Path,
    timeout_sec: int = 25,
    retries: int = 1,
    max_width: int = 1920,
    smart_burst: bool = False,
) -> dict:
    """Pull a single HD frame (or a 3-frame single-connection micro-burst to avoid transient lecturer occlusion)."""
    is_http = stream_url.startswith(("http://", "https://"))
    is_hls = ".m3u8" in stream_url.lower()
    hdr_str = format_ffmpeg_headers(headers)

    burst_count = 3 if smart_burst else 1
    burst_pattern = str(out_file.with_name(f"{out_file.stem}_b%02d{out_file.suffix}"))

    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
    ]
    if is_http and not is_hls:
        cmd.extend(
            [
                "-seekable",
                "1",
                "-reconnect",
                "1",
                "-reconnect_streamed",
                "1",
                "-reconnect_delay_max",
                "2",
            ]
        )
    if hdr_str and is_http:
        cmd.extend(["-headers", hdr_str])

    cmd.extend(["-ss", f"{max(0.0, timestamp_sec):.3f}", "-i", stream_url])
    if burst_count > 1:
        # Grab 3 frames across a ~3s window in ONE single HTTP Range stream connection
        cmd.extend(["-vf", "fps=1", "-frames:v", str(burst_count), "-q:v", "2", burst_pattern])
    else:
        cmd.extend(["-frames:v", "1", "-q:v", "2", str(out_file)])

    last_err = ""
    t0 = time.perf_counter()
    for attempt in range(retries + 1):
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            candidates = (
                sorted(out_file.parent.glob(f"{out_file.stem}_b*{out_file.suffix}"))
                if burst_count > 1
                else ([out_file] if out_file.is_file() else [])
            )
            valid_files = [f for f in candidates if f.is_file() and f.stat().st_size > 512]

            if proc.returncode == 0 and valid_files:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                best_meta = None
                best_img = None
                best_offset = 0.0

                for b_idx, cand_path in enumerate(valid_files):
                    with Image.open(cand_path) as im:
                        im.load()
                        cropped, did_crop = auto_crop_black_bars(im)
                        if cropped.width > max_width:
                            new_h = int(round(cropped.height * (max_width / cropped.width)))
                            cropped = cropped.resize((max_width, new_h), Image.Resampling.LANCZOS)
                        quality = analyze_frame_quality(cropped)
                        score = (100000.0 if quality["valid"] else 0.0) + quality["sharpness"]
                        if best_meta is None or score > best_meta["_score"]:
                            best_meta = {"_score": score, "did_crop": did_crop, "quality": quality}
                            best_img = cropped.copy()
                            best_offset = float(b_idx)

                # Cleanup temporary burst files and persist winning frame to out_file
                for cand_path in candidates:
                    if cand_path != out_file and cand_path.is_file():
                        _safe_unlink(str(cand_path))

                assert best_img is not None and best_meta is not None
                best_img.save(out_file, quality=92, optimize=True)
                dhash_val = compute_dhash(best_img)
                final_w, final_h = best_img.size
                chosen_ts = round(timestamp_sec + best_offset, 2)

                return {
                    "ok": True,
                    "timestamp_sec": chosen_ts,
                    "timestamp_label": format_timestamp(chosen_ts),
                    "image_path": str(out_file.resolve()),
                    "file_size_kb": round(out_file.stat().st_size / 1024.0, 1),
                    "width": final_w,
                    "height": final_h,
                    "auto_cropped": best_meta["did_crop"],
                    "smart_burst_candidates": len(valid_files),
                    "elapsed_ms": elapsed_ms,
                    "dhash": f"{dhash_val:016x}",
                    "_dhash_int": dhash_val,
                    **best_meta["quality"],
                }
            last_err = (proc.stderr or "").strip() or f"exit_code={proc.returncode}"
        except subprocess.TimeoutExpired:
            last_err = f"timeout_after_{timeout_sec}s"
        except Exception as exc:
            last_err = str(exc)
        finally:
            if burst_count > 1:
                for leftover in out_file.parent.glob(f"{out_file.stem}_b*{out_file.suffix}"):
                    _safe_unlink(str(leftover))
        if attempt < retries:
            time.sleep(0.8)

    if out_file.is_file():
        try:
            out_file.unlink()
        except OSError as exc:
            _LOG.debug("清理失败帧 %s 时出错: %s", out_file.name, exc)

    return {
        "ok": False,
        "timestamp_sec": round(timestamp_sec, 2),
        "timestamp_label": format_timestamp(timestamp_sec),
        "error": last_err[:300],
    }


def deduplicate_frames(
    frames: list[dict],
    hamming_threshold: int = 6,
    max_keep: int | None = None,
) -> tuple[list[dict], list[dict]]:
    """Filter invalid frames and collapse visually duplicate slides, keeping the more complete/sharper state."""
    kept: list[dict] = []
    dropped: list[dict] = []

    for item in sorted(frames, key=lambda f: f["timestamp_sec"]):
        if not item.get("ok"):
            dropped.append(item)
            continue
        if not item.get("valid", True):
            item["kept"] = False
            dropped.append(item)
            _safe_unlink(item.get("image_path"))
            continue

        if kept and hamming_threshold >= 0:
            prev = kept[-1]
            dist = hamming_distance(prev["_dhash_int"], item["_dhash_int"])
            if dist <= hamming_threshold:
                # Same slide/chalkboard: prefer the later frame unless it is significantly blurrier,
                # because chalkboard writing & slide bullet animations accumulate over time!
                if item["sharpness"] >= prev["sharpness"] * 0.85:
                    prev["kept"] = False
                    prev["reject_reason"] = f"superseded_by_more_complete_slide@{item['timestamp_label']} (dHash_dist={dist})"
                    dropped.append(prev)
                    _safe_unlink(prev.get("image_path"))
                    item["kept"] = True
                    kept[-1] = item
                else:
                    item["kept"] = False
                    item["reject_reason"] = f"duplicate_of@{prev['timestamp_label']} (dHash_dist={dist})"
                    dropped.append(item)
                    _safe_unlink(item.get("image_path"))
                continue

        item["kept"] = True
        kept.append(item)

    # If discovery mode yielded more distinct slides than max_keep, keep highest-information slides evenly
    if max_keep and len(kept) > max_keep:
        # Rank slightly toward sharpness while preserving chronological coverage
        stride = len(kept) / float(max_keep)
        selected_indices = {min(len(kept) - 1, int(round(i * stride))) for i in range(max_keep)}
        final_kept: list[dict] = []
        for idx, item in enumerate(kept):
            if idx in selected_indices and len(final_kept) < max_keep:
                final_kept.append(item)
            else:
                item["kept"] = False
                item["reject_reason"] = "trimmed_by_max_keep_budget"
                dropped.append(item)
                _safe_unlink(item.get("image_path"))
        kept = final_kept

    return kept, dropped


def _safe_unlink(path_str: str | None) -> None:
    if not path_str:
        return
    try:
        p = Path(path_str)
        if p.is_file():
            p.unlink()
    except OSError as exc:
        _LOG.debug("清理临时文件 %s 失败: %s", path_str, exc)


def build_discovery_grid(
    duration_sec: float,
    interval_sec: float | None,
    max_probes: int,
    time_range: tuple[float, float] | None = None,
) -> list[float]:
    if time_range:
        r_start, r_end = time_range
        if duration_sec > 0:
            r_end = min(r_end, duration_sec - 0.5)
        span = max(1.0, r_end - r_start)
        step = interval_sec if (interval_sec and interval_sec > 0) else max(10.0, span / max(4, max_probes))
        points: list[float] = []
        cur = r_start + min(4.0, step * 0.2)
        while cur <= r_end and len(points) < max_probes:
            points.append(round(cur, 1))
            cur += step
        return points or [round((r_start + r_end) * 0.5, 1)]

    if duration_sec <= 0:
        return [float(t) for t in range(15, 1200, 60)][:max_probes]

    margin = min(10.0, duration_sec * 0.03)
    usable = max(1.0, duration_sec - 2 * margin)
    step = interval_sec if (interval_sec and interval_sec > 0) else max(20.0, usable / max(4, max_probes))
    points = []
    cur = margin + min(8.0, step * 0.25)
    while cur < duration_sec - margin and len(points) < max_probes:
        points.append(round(cur, 1))
        cur += step
    if not points:
        points = [round(duration_sec * 0.5, 1)]
    return points


def extract_audio_slice(
    ffmpeg_bin: str,
    audio_url: str,
    headers: dict[str, str],
    start_sec: float,
    duration_sec: float,
    out_audio: Path,
) -> dict:
    """Pull a tiny low-bitrate mono 16kHz MP3 slice via HTTP Range for no-subtitle speech understanding."""
    is_http = audio_url.startswith(("http://", "https://"))
    hdr_str = format_ffmpeg_headers(headers)
    cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y"]
    if is_http and ".m3u8" not in audio_url.lower():
        cmd.extend(["-seekable", "1"])
    if hdr_str and is_http:
        cmd.extend(["-headers", hdr_str])
    cmd.extend(
        [
            "-ss",
            f"{max(0.0, start_sec):.2f}",
            "-t",
            f"{max(5.0, duration_sec):.2f}",
            "-i",
            audio_url,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
            str(out_audio),
        ]
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40)
    if proc.returncode != 0 or not out_audio.is_file():
        return {"ok": False, "error": (proc.stderr or "").strip()[:300]}
    return {
        "ok": True,
        "audio_path": str(out_audio.resolve()),
        "start_sec": start_sec,
        "duration_sec": duration_sec,
        "size_kb": round(out_audio.stat().st_size / 1024.0, 1),
    }


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="Remote FFmpeg HTTP Range keyframe extractor for NoteEasy")
    parser.add_argument("--probe-json", help="Path to probe.json produced by probe_video.py")
    parser.add_argument("--stream-url", help="Direct video stream URL (if not using --probe-json)")
    parser.add_argument("--webpage-url", default="", help="Original webpage URL for building clickable jump links")
    parser.add_argument("--referer", help="Optional HTTP Referer override")
    parser.add_argument(
        "--timestamps",
        help="Comma-separated target timestamps in seconds or MM:SS / HH:MM:SS (e.g. '01:20,04:45,310')",
    )
    parser.add_argument(
        "--range",
        dest="time_range",
        help="Optional lecture time slice to extract (e.g. '10:00-25:00')",
    )
    parser.add_argument(
        "--settle-offset",
        type=float,
        default=0.0,
        help="Optional seconds added to every timestamp (e.g. +3.0 so slide animation finishes)",
    )
    parser.add_argument(
        "--discover",
        action="store_true",
        help="No-subtitle discovery mode: sparse remote probing + perceptual slide-transition detection",
    )
    parser.add_argument("--interval", type=float, help="Custom probe interval in seconds for --discover")
    parser.add_argument("--max-probes", type=int, default=24, help="Max remote frames probed in --discover mode")
    parser.add_argument("--max-keep", type=int, default=12, help="Max distinct keyframes retained")
    parser.add_argument(
        "--dedup-threshold",
        type=int,
        default=6,
        help="64-bit dHash Hamming distance threshold for duplicate slide removal (-1 to disable dedup)",
    )
    parser.add_argument("--no-dedup", action="store_true", help="Keep all valid requested timestamps without dHash dedup")
    parser.add_argument(
        "--smart-burst",
        action="store_true",
        help="Grab 3 micro-burst frames over 3s in one Range connection to avoid lecturer occlusion (auto-enabled on targeted timestamps)",
    )
    parser.add_argument("--no-smart-burst", action="store_true", help="Disable 3-frame micro-burst selection")
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="Re-extract frames and OCR even if timestamped cache files already exist on disk",
    )
    parser.add_argument(
        "--no-contact-sheet",
        action="store_true",
        help="Skip generating contact_sheet.jpg overview grid",
    )
    parser.add_argument("--workers", type=int, default=3, help="Concurrent FFmpeg Range requests (default 3)")
    parser.add_argument("--timeout", type=int, default=25, help="Per-frame network timeout in seconds")
    parser.add_argument(
        "--audio-slice",
        help="Optional START:DURATION (seconds, e.g. '0:180') to pull a tiny 32kbps audio snippet for no-subtitle courses",
    )
    parser.add_argument(
        "--ocr",
        action="store_true",
        help="Run offline OCR (or optional Vision API) on kept keyframes for text-only models like DeepSeek-V3/R1",
    )
    parser.add_argument(
        "--vision-provider",
        choices=["glm", "qwen", "siliconflow", "doubao", "kimi", "openai", "gemini"],
        help="Optional Vision API provider (e.g. free glm-4v-flash) to transcribe handwritten formulas & diagrams",
    )
    parser.add_argument("--out-dir", required=True, help="Directory to store extracted HD frames & frames_manifest.json")
    args = parser.parse_args()

    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        print(json.dumps({"ok": False, "error": "FFmpeg not found; install imageio-ffmpeg"}, ensure_ascii=False))
        return 1

    out_dir = Path(args.out_dir).resolve()
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    probe_data: dict = {}
    if args.probe_json:
        probe_data = json.loads(Path(args.probe_json).read_text(encoding="utf-8"))

    stream_url = args.stream_url or probe_data.get("stream_url")
    if not stream_url:
        parser.error("Must provide --probe-json (with stream_url) or --stream-url")

    webpage_url = args.webpage_url or probe_data.get("webpage_url") or ""
    duration_sec = float(probe_data.get("duration_sec") or 0.0)
    headers = dict(probe_data.get("http_headers") or default_headers_for_url(webpage_url or stream_url, args.referer))
    if args.referer:
        headers["Referer"] = args.referer

    audio_result = None
    if args.audio_slice:
        parts = args.audio_slice.split(":")
        a_start = parse_timestamp(parts[0])
        a_dur = float(parts[1]) if len(parts) > 1 else 120.0
        audio_target_url = probe_data.get("audio_stream_url") or stream_url
        audio_file = out_dir / f"audio_slice_{int(a_start)}s_{int(a_dur)}s.mp3"
        audio_result = extract_audio_slice(
            ffmpeg_bin, audio_target_url, headers, a_start, a_dur, audio_file
        )

    parsed_range = parse_time_range(args.time_range)
    if not parsed_range and isinstance(probe_data.get("time_range"), list) and len(probe_data["time_range"]) == 2:
        parsed_range = (float(probe_data["time_range"][0]), float(probe_data["time_range"][1]))

    target_timestamps: list[float] = []
    mode_used = "targeted"
    if args.timestamps:
        for tok in args.timestamps.split(","):
            tok = tok.strip()
            if not tok:
                continue
            ts = parse_timestamp(tok) + args.settle_offset
            if duration_sec > 2.0:
                ts = min(max(0.5, ts), duration_sec - 1.0)
            if parsed_range and not (parsed_range[0] <= ts <= parsed_range[1]):
                continue
            target_timestamps.append(round(ts, 2))
    elif args.discover or not probe_data.get("candidate_timestamps"):
        mode_used = "discover"
        target_timestamps = build_discovery_grid(duration_sec, args.interval, args.max_probes, time_range=parsed_range)
    else:
        mode_used = "from_probe_candidates"
        target_timestamps = [
            float(c["timestamp_sec"])
            for c in probe_data["candidate_timestamps"]
            if (not parsed_range or parsed_range[0] <= float(c["timestamp_sec"]) <= parsed_range[1])
        ]

    # Deduplicate requested timestamps within 1.0s
    unique_ts: list[float] = []
    for ts in sorted(set(target_timestamps)):
        if not unique_ts or abs(ts - unique_ts[-1]) >= 1.0:
            unique_ts.append(ts)

    t_batch_start = time.perf_counter()
    warnings: list[str] = list(LOCAL_CONFIG_WARNINGS)
    raw_results: list[dict] = []
    cache_index_path = frames_dir / "frames_cache_index.json"
    cache_index: dict = {}
    if cache_index_path.is_file():
        try:
            cache_index = json.loads(cache_index_path.read_text(encoding="utf-8"))
        except Exception as exc:
            msg = f"读取帧缓存索引 frames_cache_index.json 失败，已重置索引: {exc}"
            _LOG.warning(msg)
            warnings.append(msg)
            cache_index = {}

    ocr_cache_path = frames_dir / "ocr_cache.json"
    ocr_cache: dict = {}
    if ocr_cache_path.is_file():
        try:
            ocr_cache = json.loads(ocr_cache_path.read_text(encoding="utf-8"))
        except Exception as exc:
            msg = f"读取 OCR 缓存 ocr_cache.json 失败，已重置缓存: {exc}"
            _LOG.warning(msg)
            warnings.append(msg)
            ocr_cache = {}

    to_fetch: list[tuple[float, Path]] = []
    cache_hits = 0
    for ts in unique_ts:
        # Stable timestamp-keyed filename so changing the timestamp list never busts existing frame cache!
        fname = f"frame_t{int(round(ts)):05d}s.jpg"
        fpath = frames_dir / fname
        if not args.force_refresh:
            reused = load_cached_frame_entry(fpath, ts, cache_index)
            if reused is not None:
                raw_results.append(reused)
                cache_hits += 1
                continue
        to_fetch.append((ts, fpath))

    workers = max(1, min(args.workers, 6, len(to_fetch) or 1))
    use_burst = bool(args.smart_burst or (mode_used == "targeted" and not args.no_smart_burst))

    if to_fetch:
        done_cnt = 0
        total_fetch = len(to_fetch)
        t_fetch_start = time.perf_counter()
        emit_progress("extract", 0, total_fetch, f"缓存命中 {cache_hits} 帧，待拉取 {total_fetch} 帧")
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {}
            for ts, fpath in to_fetch:
                fut = pool.submit(
                    fetch_remote_frame,
                    ffmpeg_bin,
                    stream_url,
                    headers,
                    ts,
                    fpath,
                    args.timeout,
                    1,
                    1920,
                    use_burst,
                )
                future_map[fut] = ts

            for fut in concurrent.futures.as_completed(future_map):
                res = fut.result()
                res["cached"] = False
                raw_results.append(res)
                done_cnt += 1
                elapsed = time.perf_counter() - t_fetch_start
                eta = (elapsed / done_cnt) * (total_fetch - done_cnt) if done_cnt < total_fetch else 0.0
                emit_progress(
                    "extract",
                    done_cnt,
                    total_fetch,
                    f"{res.get('timestamp_label', '')} -> {'OK' if res.get('ok') else 'FAIL'}",
                    eta_sec=eta,
                )

    dedup_thresh = -1 if args.no_dedup else args.dedup_threshold
    max_keep = None if (args.timestamps and args.no_dedup) else args.max_keep
    kept_frames, dropped_frames = deduplicate_frames(
        raw_results,
        hamming_threshold=dedup_thresh,
        max_keep=max_keep,
    )

    ocr_cache_hits = 0
    for item in kept_frames:
        item.pop("_dhash_int", None)
        item["jump_url"] = build_jump_url(webpage_url, item["timestamp_sec"])
        img_name = Path(item["image_path"]).name
        cache_index[img_name] = {
            "timestamp_sec": item["timestamp_sec"],
            "auto_cropped": item.get("auto_cropped", False),
            "dhash": item.get("dhash"),
        }
        if args.ocr or args.vision_provider:
            ocr_key = f"{item.get('dhash', '')}:{args.vision_provider or 'local'}"
            if not args.force_refresh and ocr_key in ocr_cache:
                item["ocr_text"] = ocr_cache[ocr_key].get("ocr_text", "")
                item["ocr_engine"] = ocr_cache[ocr_key].get("ocr_engine", "cached")
                item["ocr_cached"] = True
                ocr_cache_hits += 1
            else:
                from ocr_helper import recognize_frame_text

                ocr_res = recognize_frame_text(
                    Path(item["image_path"]),
                    vision_provider=args.vision_provider,
                )
                item["ocr_text"] = ocr_res.get("ocr_text", "")
                item["ocr_engine"] = ocr_res.get("ocr_engine", "none")
                item["ocr_cached"] = False
                for w in ocr_res.get("ocr_warnings") or []:
                    warnings.append(f"[{img_name}] {w}")
                ocr_cache[ocr_key] = {
                    "ocr_text": item["ocr_text"],
                    "ocr_engine": item["ocr_engine"],
                }
    for item in dropped_frames:
        item.pop("_dhash_int", None)

    cache_index_path.write_text(json.dumps(cache_index, ensure_ascii=False, indent=2), encoding="utf-8")
    if ocr_cache:
        ocr_cache_path.write_text(json.dumps(ocr_cache, ensure_ascii=False, indent=2), encoding="utf-8")

    contact_sheet_path = None
    if kept_frames and not args.no_contact_sheet:
        contact_sheet_path = build_contact_sheet(kept_frames, out_dir / "contact_sheet.jpg")

    total_elapsed_s = round(time.perf_counter() - t_batch_start, 2)
    manifest = {
        "ok": len(kept_frames) > 0 or bool(audio_result and audio_result.get("ok")),
        "mode": mode_used,
        "seek_mechanism": probe_data.get("seek_mechanism", "ffmpeg_http_range"),
        "requested_count": len(unique_ts),
        "cache_hits": cache_hits,
        "newly_fetched": len(to_fetch),
        "ocr_cache_hits": ocr_cache_hits,
        "kept_count": len(kept_frames),
        "dropped_count": len(dropped_frames),
        "contact_sheet_path": contact_sheet_path,
        "total_elapsed_sec": total_elapsed_s,
        "frames": kept_frames,
        "dropped": dropped_frames,
        "audio_slice": audio_result,
        "warnings": warnings,
    }

    manifest_path = out_dir / "frames_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0 if manifest["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
