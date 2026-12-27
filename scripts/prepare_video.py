#!/usr/bin/env python3
"""One-shot resumable preparation entrypoint for NoteEasy (probe + frames + contact sheet).

Cuts AI Agent tool calls and context tokens dramatically:
  1. Uses deterministic video-keyed cache directory (`jobs/<platform>_<video_id>_p<N>`) so interrupted
     runs resume cleanly without redoing subtitles, ASR, frames, or OCR.
  2. Runs probe_video.py (reusing fresh cache or refreshing only expired CDN stream_url) +
     extract_frames.py (skipping already-extracted timestamp frames and building ONE `contact_sheet.jpg`).
  3. Reports whether `note_payload.json` already exists in the job directory so synthesis can be resumed directly.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import build_video_cache_key, configure_stdio_utf8, get_job_cache_dir, parse_time_range

SCRIPTS_DIR = Path(__file__).resolve().parent


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="One-shot resumable lecture preparation for NoteEasy")
    parser.add_argument("--url", required=True, help="Online lecture video URL (Bilibili, YouTube, MOOC)")
    parser.add_argument("--stream-url", help="Optional direct .m3u8/.mp4 override for SPA MOOCs")
    parser.add_argument("--page", type=int, help="1-based episode index (?p=N)")
    parser.add_argument("--range", dest="time_range", help="Optional lecture slice (e.g. '10:00-25:00')")
    parser.add_argument("--title", help="Optional custom title")
    parser.add_argument("--out-dir", help="Optional custom work dir (defaults to deterministic video cache dir)")
    parser.add_argument("--timestamps", help="Optional explicit comma-separated timestamps")
    parser.add_argument("--max-keep", type=int, default=10, help="Max keyframes to retain (default 10)")
    parser.add_argument("--ocr", action="store_true", help="Enable offline OCR on kept frames (for text-only models like DeepSeek)")
    parser.add_argument("--vision-provider", choices=["glm", "qwen", "siliconflow", "doubao", "kimi", "openai", "gemini"])
    parser.add_argument("--auto-asr", action="store_true", help="Enable remote audio ASR fallback when no subtitles exist")
    parser.add_argument("--force-refresh", action="store_true", help="Ignore existing cache and re-probe/re-extract")
    args = parser.parse_args()

    parsed_range = parse_time_range(args.time_range)
    job_dir = (
        Path(args.out_dir).resolve()
        if args.out_dir
        else get_job_cache_dir(args.url, page=args.page, time_range=parsed_range)
    )
    job_dir.mkdir(parents=True, exist_ok=True)
    cache_key = build_video_cache_key(args.url, page=args.page, time_range=parsed_range)

    # Stage 1: Probe (with smart cache reuse & stream TTL refresh)
    probe_cmd = [sys.executable, str(SCRIPTS_DIR / "probe_video.py"), "--url", args.url, "--out-dir", str(job_dir)]
    if args.stream_url:
        probe_cmd.extend(["--stream-url", args.stream_url])
    if args.page is not None:
        probe_cmd.extend(["--page", str(args.page)])
    if args.time_range:
        probe_cmd.extend(["--range", args.time_range])
    if args.title:
        probe_cmd.extend(["--title", args.title])
    if args.auto_asr:
        probe_cmd.append("--auto-asr")
    if args.force_refresh:
        probe_cmd.append("--force-refresh")

    p1 = subprocess.run(probe_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if p1.returncode != 0:
        print(p1.stdout or p1.stderr)
        return p1.returncode

    probe_path = job_dir / "probe.json"
    probe_data = json.loads(probe_path.read_text(encoding="utf-8"))
    try:
        probe_stdout = json.loads(p1.stdout)
        probe_cache_hit = probe_stdout.get("cache_hit", probe_data.get("cache_hit", "miss"))
    except Exception:
        probe_cache_hit = probe_data.get("cache_hit", "miss")

    # Stage 2: Extract frames (skips cached timestamp frames & builds contact_sheet.jpg)
    ext_cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "extract_frames.py"),
        "--probe-json",
        str(probe_path),
        "--max-keep",
        str(args.max_keep),
        "--out-dir",
        str(job_dir),
    ]
    if args.timestamps:
        ext_cmd.extend(["--timestamps", args.timestamps])
    elif not probe_data.get("candidate_timestamps"):
        ext_cmd.append("--discover")
    if args.time_range:
        ext_cmd.extend(["--range", args.time_range])
    if args.ocr:
        ext_cmd.append("--ocr")
    if args.vision_provider:
        ext_cmd.extend(["--vision-provider", args.vision_provider])
    if args.force_refresh:
        ext_cmd.append("--force-refresh")

    p2 = subprocess.run(ext_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if p2.returncode != 0:
        print(p2.stdout or p2.stderr)
        return p2.returncode

    manifest_path = job_dir / "frames_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    payload_file = job_dir / "note_payload.json"
    has_existing_payload = payload_file.is_file() and payload_file.stat().st_size > 20

    compact_frames = [
        {
            "index": idx,
            "timestamp_sec": fr.get("timestamp_sec"),
            "timestamp_label": fr.get("timestamp_label"),
            "image_path": fr.get("image_path"),
            "jump_url": fr.get("jump_url"),
            "cached": fr.get("cached", False),
            **({"ocr_text": fr.get("ocr_text", "")[:240]} if fr.get("ocr_text") else {}),
        }
        for idx, fr in enumerate(manifest.get("frames") or [], start=1)
    ]

    summary = {
        "ok": True,
        "cache_key": cache_key,
        "job_dir": str(job_dir),
        "title": probe_data.get("title"),
        "platform": probe_data.get("platform"),
        "uploader": probe_data.get("uploader"),
        "duration_label": probe_data.get("duration_label"),
        "webpage_url": probe_data.get("webpage_url"),
        "probe_cache_hit": probe_cache_hit,
        "has_subtitles": probe_data.get("has_subtitles", False),
        "recommended_transcript_file": probe_data.get("recommended_transcript_file"),
        "transcript_path": probe_data.get("transcript_path"),
        "transcript_digest_path": probe_data.get("transcript_digest_path"),
        "transcript_line_count": probe_data.get("transcript_line_count", 0),
        "contact_sheet_path": manifest.get("contact_sheet_path"),
        "frames_cache_hits": manifest.get("cache_hits", 0),
        "frames_newly_fetched": manifest.get("newly_fetched", 0),
        "frames": compact_frames,
        "existing_note_payload_path": str(payload_file) if has_existing_payload else None,
        "next_step_hint": (
            "已有现成 note_payload.json，可直接传给 render_notes.py 断点续跑渲染；"
            if has_existing_payload
            else "仅需 1 次 read_file 查看 contact_sheet.jpg + recommended_transcript_file 即可编写 note_payload.json。"
        ),
        "warnings": probe_data.get("warnings") or [],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
