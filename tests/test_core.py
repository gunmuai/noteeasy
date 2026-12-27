#!/usr/bin/env python3
"""Automated regression test suite for NoteEasy core pipeline."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import docx
import pymupdf
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from common import (  # noqa: E402
    build_jump_url,
    build_video_cache_key,
    detect_platform,
    format_timestamp,
    is_stream_url_fresh,
    parse_timestamp,
)
from extract_frames import (  # noqa: E402
    auto_crop_black_bars,
    build_contact_sheet,
    compute_dhash,
    deduplicate_frames,
    load_cached_frame_entry,
)
from probe_video import (  # noqa: E402
    clean_and_merge_segments,
    generate_transcript_digest,
    parse_subtitle_payload,
)
from render_notes import latex_to_math_html, latex_to_readable_unicode  # noqa: E402


class TestNoteEasyCore(unittest.TestCase):
    def test_platform_and_jump_urls(self) -> None:
        self.assertEqual(detect_platform("https://www.bilibili.com/video/BV1Eb411u7Fw?p=5"), "bilibili")
        self.assertEqual(detect_platform("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "youtube")
        self.assertEqual(detect_platform("https://www.icourse163.org/learn/BIT-268001"), "mooc")
        self.assertEqual(detect_platform("https://cdn.univ.edu.cn/course/lec01.m3u8"), "direct_media")

        # Must preserve Bilibili ?p=5 parameter when adding timestamp t=255
        bili_jump = build_jump_url("https://www.bilibili.com/video/BV1Eb411u7Fw?p=5", 255)
        self.assertIn("p=5", bili_jump)
        self.assertIn("t=255", bili_jump)

        yt_jump = build_jump_url("https://www.youtube.com/watch?v=abc123XYZ", 90)
        self.assertIn("t=90s", yt_jump)

        self.assertEqual(parse_timestamp("04:15"), 255.0)
        self.assertEqual(parse_timestamp("01:02:03"), 3723.0)
        self.assertEqual(format_timestamp(255), "04:15")

    def test_subtitle_parsers_and_rollup_dedup(self) -> None:
        # 1. Bilibili BCC JSON
        bili_raw = json.dumps({"body": [{"from": 1.0, "to": 3.5, "content": "同学们好"}, {"from": 4.0, "to": 7.0, "content": "今天讲泰勒公式"}]})
        segs = parse_subtitle_payload(bili_raw, "json")
        self.assertEqual(len(segs), 2)

        # 2. YouTube rolling VTT deduplication
        vtt_raw = (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:03.000\n"
            "binary search invariant\n\n"
            "00:00:03.000 --> 00:00:06.000\n"
            "binary search invariant eliminates half the array\n"
        )
        vtt_segs = clean_and_merge_segments(parse_subtitle_payload(vtt_raw, "vtt"), merge_window_sec=1.0)
        self.assertEqual(len(vtt_segs), 2)
        self.assertEqual(vtt_segs[1]["text"], "eliminates half the array")

    def test_black_bar_crop_and_dhash_dedup(self) -> None:
        # Create synthetic 16:9 image with top/bottom black bars around a bright slide
        img = Image.new("RGB", (640, 360), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 50, 639, 310], fill=(245, 247, 250))
        draw.rectangle([80, 100, 560, 240], outline=(20, 40, 120), width=4)

        cropped, did_crop = auto_crop_black_bars(img)
        self.assertTrue(did_crop)
        self.assertLess(cropped.height, 300)

        h = compute_dhash(cropped)
        frames = [
            {"ok": True, "valid": True, "timestamp_sec": 10.0, "timestamp_label": "00:10", "sharpness": 400.0, "_dhash_int": h},
            {"ok": True, "valid": True, "timestamp_sec": 22.0, "timestamp_label": "00:22", "sharpness": 550.0, "_dhash_int": h},
        ]
        kept, dropped = deduplicate_frames(frames, hamming_threshold=6)
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(dropped), 1)
        # Should keep the later, more complete chalkboard state (22.0s)
        self.assertEqual(kept[0]["timestamp_sec"], 22.0)

    def test_math_conversion_and_full_render_with_bookmarks_and_md(self) -> None:
        html_math = latex_to_math_html(r"\frac{f^{(k)}(x_0)}{k!}")
        self.assertIn('class="mfrac"', html_math)
        self.assertIn("<sub>0</sub>", html_math)

        uni_math = latex_to_readable_unicode(r"R_g \subseteq D_f")
        self.assertIn("⊆", uni_math)

        with tempfile.TemporaryDirectory(prefix="noteeasy_ut_") as tmp:
            tmp_dir = Path(tmp)
            sample_json = REPO_ROOT / "examples" / "sample_note_payload.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "render_notes.py"),
                    "--input",
                    str(sample_json),
                    "--out-dir",
                    str(tmp_dir),
                    "--with-md",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            report = json.loads(proc.stdout)
            self.assertTrue(report["ok"])
            self.assertTrue(Path(report["docx_path"]).is_file())
            self.assertTrue(Path(report["pdf_path"]).is_file())
            self.assertTrue(Path(report["md_path"]).is_file())
            self.assertGreaterEqual(report["pdf_bookmarks"], 3)

            # Verify PDF TOC bookmarks actually written inside PDF
            with pymupdf.open(report["pdf_path"]) as pdoc:
                toc = pdoc.get_toc()
                self.assertGreaterEqual(len(toc), 3)

            # Verify Word native subscript/superscript runs
            d = docx.Document(report["docx_path"])
            has_sub_or_sup = any(
                run.font.subscript or run.font.superscript
                for tbl in d.tables
                for row in tbl.rows
                for cell in row.cells
                for p in cell.paragraphs
                for run in p.runs
            )
            self.assertTrue(has_sub_or_sup)

    def test_mcp_server_tools_and_transcript_pagination(self) -> None:
        with tempfile.TemporaryDirectory(prefix="noteeasy_mcp_ut_") as tmp:
            t_file = Path(tmp) / "transcript.txt"
            t_file.write_text("\n".join(f"[00:{i:02d}] Line {i}" for i in range(1, 16)), encoding="utf-8")

            proc = subprocess.Popen(
                [sys.executable, str(SCRIPTS_DIR / "mcp_server.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "noteeasy_read_transcript",
                        "arguments": {"transcript_path": str(t_file), "start_line": 6, "max_lines": 5},
                    },
                },
            ]
            out, _ = proc.communicate("\n".join(json.dumps(r) for r in reqs) + "\n", timeout=25)
            responses = [json.loads(line) for line in out.strip().splitlines()]
            self.assertEqual(len(responses), 3)
            tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
            self.assertIn("noteeasy_prepare_video", tool_names)
            self.assertIn("noteeasy_list_episodes", tool_names)
            self.assertIn("noteeasy_read_transcript", tool_names)

            page_data = json.loads(responses[2]["result"]["content"][0]["text"])
            self.assertEqual(page_data["start_line"], 6)
            self.assertEqual(page_data["end_line"], 10)
            self.assertTrue(page_data["has_more"])

    def test_v13_staged_cache_contact_sheet_digest_and_asr_doctor(self) -> None:
        # 1. Deterministic video cache keys & CDN stream TTL freshness guard
        self.assertEqual(
            build_video_cache_key("https://www.bilibili.com/video/BV1Eb411u7Fw?p=3"),
            "bilibili_BV1Eb411u7Fw_p3",
        )
        self.assertEqual(
            build_video_cache_key("https://youtu.be/dQw4w9WgXcQ"),
            "youtube_dQw4w9WgXcQ",
        )
        self.assertFalse(
            is_stream_url_fresh({"stream_url": "https://cdn.example.com/v.m4s?deadline=1700000000", "probed_at": 1700000000})
        )
        self.assertTrue(
            is_stream_url_fresh({"stream_url": "https://cdn.example.com/v.m4s?deadline=2999999999", "probed_at": 1700000000})
        )

        # 2. Long transcript structural digest compression
        long_segs = [
            {"start": i * 25.0, "end": i * 25.0 + 20.0, "text": f"第{i}段讲解，核心定理公式推导要点 {i}"}
            for i in range(80)
        ]
        digest_md = generate_transcript_digest(long_segs, chapters=[], duration_sec=2000.0, title="高数长课测试")
        self.assertIn("字幕结构化速览", digest_md)
        self.assertIn("`L1-", digest_md)

        # 3. Cached frame reuse + Contact Sheet grid + render --skip-if-fresh & preview_sheet.png
        with tempfile.TemporaryDirectory(prefix="noteeasy_v13_") as tmp:
            tmp_dir = Path(tmp)
            f1 = tmp_dir / "frame_t00120s.jpg"
            f2 = tmp_dir / "frame_t00360s.jpg"
            for fp, col in ((f1, (40, 80, 60)), (f2, (50, 70, 110))):
                im = Image.new("RGB", (640, 360), col)
                dr = ImageDraw.Draw(im)
                dr.rectangle([40, 40, 600, 320], outline=(240, 240, 240), width=4)
                im.save(fp)

            reused = load_cached_frame_entry(f1, 120.0, {})
            self.assertIsNotNone(reused)
            self.assertTrue(reused["cached"])
            self.assertEqual(reused["elapsed_ms"], 0)

            sheet = build_contact_sheet(
                [
                    {"timestamp_label": "02:00", "image_path": str(f1)},
                    {"timestamp_label": "06:00", "image_path": str(f2)},
                ],
                tmp_dir / "contact_sheet.jpg",
            )
            self.assertIsNotNone(sheet)
            self.assertTrue(Path(sheet).is_file())

            # Verify render_notes --render-preview creates preview_sheet.png and --skip-if-fresh works
            sample_json = REPO_ROOT / "examples" / "sample_note_payload.json"
            r1 = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "render_notes.py"), "--input", str(sample_json), "--out-dir", str(tmp_dir / "out"), "--render-preview"],
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(r1.returncode, 0, msg=r1.stderr)
            rep1 = json.loads(r1.stdout)
            self.assertTrue(rep1["preview_sheet_path"] and Path(rep1["preview_sheet_path"]).is_file())

            r2 = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "render_notes.py"), "--input", str(sample_json), "--out-dir", str(tmp_dir / "out"), "--skip-if-fresh"],
                capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(r2.returncode, 0)
            self.assertTrue(json.loads(r2.stdout)["skipped_cached"])

        # 4. Doctor actionable ASR diagnostics + pyproject.toml extras
        self.assertIn("[asr]", (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8").replace("asr =", "[asr]"))
        doc_proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "doctor.py"), "--json"],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        doc_json = json.loads(doc_proc.stdout)
        self.assertIn("asr_diagnostics", doc_json)
        self.assertIn("pyproject_extras", doc_json["asr_diagnostics"]["install_commands"])


if __name__ == "__main__":
    unittest.main()
