#!/usr/bin/env python3
"""Offline local-MP4 end-to-end regression test & stage benchmark recorder for NoteEasy.

Synthesizes a tiny 6-second 1280x720 H.264 lecture MP4 via bundled FFmpeg containing:
  - 0.0–2.0s: Slide 1 (clean bright slide with distinct layout)
  - 2.0–4.0s: Slide 2 (held steady so timestamps 2.4s & 3.3s test dHash deduplication)
  - 4.0–6.0s: Slide 3 (letterboxed with 110px black top/bottom bars to test auto_crop_black_bars)

Then exercises the real CLI pipeline end-to-end:
  probe_video.py -> extract_frames.py (Pass 1 + Pass 2 cached + contact_sheet.jpg)
  -> render_notes.py (.docx + .pdf with TOC bookmarks + .md + preview_sheet.png)
and persists factual timing & context-budget metrics to `benchmark_last.json`.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import docx
import pymupdf
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from common import find_ffmpeg, get_noteeasy_home  # noqa: E402


def _create_synthetic_lecture_mp4(work_dir: Path) -> Path:
    """Create a 6-second 1280x720 H.264 MP4 with 3 distinct synthetic lecture slides (<150 KB)."""
    ffmpeg_bin = find_ffmpeg()
    assert ffmpeg_bin, "FFmpeg binary is required for E2E local MP4 test"

    slides_dir = work_dir / "src_slides"
    slides_dir.mkdir(parents=True, exist_ok=True)

    # Slide 1 (0-2s): Left-heavy architecture blocks on light canvas
    s1 = Image.new("RGB", (1280, 720), (248, 250, 252))
    d1 = ImageDraw.Draw(s1)
    d1.rectangle([40, 40, 1240, 130], fill=(30, 58, 138))
    d1.rectangle([60, 180, 560, 620], fill=(219, 234, 254), outline=(37, 99, 235), width=6)
    for y in range(210, 580, 55):
        d1.line([90, y, 520, y], fill=(15, 23, 42), width=8)
    s1_path = slides_dir / "slide_1.png"
    s1.save(s1_path)

    # Slide 2 (2-4s): Dark chalkboard with right-side derivation grid
    s2 = Image.new("RGB", (1280, 720), (34, 72, 56))
    d2 = ImageDraw.Draw(s2)
    d2.ellipse([120, 160, 460, 500], outline=(245, 245, 245), width=8)
    d2.rectangle([580, 120, 1180, 600], outline=(254, 240, 138), width=6)
    for x in range(620, 1150, 90):
        d2.line([x, 140, x, 580], fill=(226, 232, 240), width=4)
    s2_path = slides_dir / "slide_2.png"
    s2.save(s2_path)

    # Slide 3 (4-6s): Letterboxed slide (110px black bars top & bottom) to verify auto-crop!
    s3 = Image.new("RGB", (1280, 720), (0, 0, 0))
    d3 = ImageDraw.Draw(s3)
    d3.rectangle([0, 110, 1279, 609], fill=(252, 249, 242))
    d3.rectangle([80, 150, 1200, 230], fill=(15, 23, 42))
    d3.rectangle([80, 260, 600, 560], fill=(254, 243, 199), outline=(217, 119, 6), width=5)
    d3.rectangle([660, 260, 1200, 560], fill=(220, 252, 231), outline=(5, 150, 105), width=5)
    s3_path = slides_dir / "slide_3.png"
    s3.save(s3_path)

    mp4_path = work_dir / "sample_lecture.mp4"
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-loop", "1", "-t", "2", "-i", str(s1_path),
        "-loop", "1", "-t", "2", "-i", str(s2_path),
        "-loop", "1", "-t", "2", "-i", str(s3_path),
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0,format=yuv420p[v]",
        "-map", "[v]",
        "-r", "15",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-g", "15",
        str(mp4_path),
    ]
    subprocess.check_call(cmd, timeout=45)
    return mp4_path


class TestLocalMp4EndToEnd(unittest.TestCase):
    def test_full_local_mp4_pipeline_and_benchmark(self) -> None:
        with tempfile.TemporaryDirectory(prefix="noteeasy_e2e_mp4_") as tmp:
            tmp_dir = Path(tmp)
            job_dir = tmp_dir / "job"
            out_dir = tmp_dir / "out"
            mp4_file = _create_synthetic_lecture_mp4(tmp_dir)
            self.assertTrue(mp4_file.is_file() and mp4_file.stat().st_size > 10_000)

            # 1. Probe local MP4 via real CLI
            t0 = time.perf_counter()
            p_probe = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "probe_video.py"),
                    "--stream-url",
                    str(mp4_file),
                    "--title",
                    "端到端实测：二分查找与复杂度推导",
                    "--out-dir",
                    str(job_dir),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=45,
            )
            probe_ms = int((time.perf_counter() - t0) * 1000)
            self.assertEqual(p_probe.returncode, 0, msg=p_probe.stderr)
            probe_res = json.loads(p_probe.stdout)
            self.assertTrue(probe_res["ok"])
            self.assertGreaterEqual(probe_res["duration_sec"], 5.5)
            self.assertIn("warnings", probe_res)

            # 2. Extract frames Pass 1 (4 timestamps: 2.2s & 3.5s are duplicates on Slide 2; 5.0s has black bars!)
            t1 = time.perf_counter()
            p_ext1 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "extract_frames.py"),
                    "--probe-json",
                    str(job_dir / "probe.json"),
                    "--timestamps",
                    "0.6,2.2,3.5,5.0",
                    "--no-smart-burst",
                    "--out-dir",
                    str(job_dir),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            extract_pass1_ms = int((time.perf_counter() - t1) * 1000)
            self.assertEqual(p_ext1.returncode, 0, msg=p_ext1.stderr)
            m1 = json.loads(p_ext1.stdout)
            self.assertTrue(m1["ok"])
            self.assertEqual(m1["requested_count"], 4)
            self.assertEqual(m1["kept_count"], 3, msg="Slide 2 duplicate timestamps should collapse via dHash")
            self.assertEqual(m1["newly_fetched"], 4)
            self.assertTrue(m1["contact_sheet_path"] and Path(m1["contact_sheet_path"]).is_file())
            self.assertIn("warnings", m1)

            # Verify Slide 3 letterbox auto-crop trimmed the 110px top/bottom black bars
            slide3 = m1["frames"][-1]
            self.assertTrue(slide3["auto_cropped"], msg="Letterboxed Slide 3 must be auto-cropped")
            self.assertLess(slide3["height"], 650)

            # 3. Extract frames Pass 2 on kept timestamps -> 100% cache hit, 0 FFmpeg calls!
            kept_ts_str = ",".join(str(fr["timestamp_sec"]) for fr in m1["frames"])
            t2 = time.perf_counter()
            p_ext2 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "extract_frames.py"),
                    "--probe-json",
                    str(job_dir / "probe.json"),
                    "--timestamps",
                    kept_ts_str,
                    "--no-smart-burst",
                    "--out-dir",
                    str(job_dir),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            extract_pass2_cached_ms = int((time.perf_counter() - t2) * 1000)
            self.assertEqual(p_ext2.returncode, 0, msg=p_ext2.stderr)
            m2 = json.loads(p_ext2.stdout)
            self.assertEqual(m2["cache_hits"], 3)
            self.assertEqual(m2["newly_fetched"], 0)

            # 4. Build realistic note_payload.json embedding all 3 extracted frames -> render .docx, .pdf, .md
            payload = {
                "title": "端到端实测：二分查找与复杂度推导",
                "subtitle": "本地 MP4 自动抽帧与双格式排版回归验证",
                "meta": {
                    "subject_tag": "计算机科学 · 算法回归测试",
                    "platform": "Local MP4",
                    "duration": probe_res["duration_label"],
                },
                "knowledge_map": [
                    {
                        "node": "折半缩界思想与不变量",
                        "children": ["左闭右闭 `[L, R]` 与下界公式 $T(n) = O(\\log_2 n)$"],
                    }
                ],
                "sections": [
                    {
                        "title": "一、区间不变量与板书推导",
                        "timestamp_sec": m1["frames"][0]["timestamp_sec"],
                        "points": ["**核心不变量**：每轮迭代严格减半，时间复杂度 $O(\\log_2 n)$。"],
                        "formulas": [r"T(n) = T\left(\frac{n}{2}\right) + O(1)"],
                        "frames": [
                            {"image_path": m1["frames"][0]["image_path"], "caption": "图 1：架构示意帧"},
                            {"image_path": m1["frames"][1]["image_path"], "caption": "图 2：去重后保留板书帧"},
                        ],
                    },
                    {
                        "title": "二、自动裁黑边与考前坑点",
                        "timestamp_sec": m1["frames"][2]["timestamp_sec"],
                        "points": ["确认上下黑边裁除正常，输出无溢出。"],
                        "frames": [
                            {"image_path": m1["frames"][2]["image_path"], "caption": "图 3：自动裁除黑边后的课件帧"},
                        ],
                        "callout": {"kind": "pitfall", "title": "边界警示", "text": "谨防 `left + right` 整数溢出。"},
                    },
                ],
                "quiz": [
                    {"question": "二分查找的最坏时间复杂度是多少？", "answer": "$O(\\log_2 n)$。"}
                ],
            }
            payload_path = job_dir / "note_payload.json"
            payload_text = json.dumps(payload, ensure_ascii=False, indent=2)
            payload_path.write_text(payload_text, encoding="utf-8")

            t3 = time.perf_counter()
            p_ren = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "render_notes.py"),
                    "--input",
                    str(payload_path),
                    "--out-dir",
                    str(out_dir),
                    "--render-preview",
                    "--with-md",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            render_ms = int((time.perf_counter() - t3) * 1000)
            self.assertEqual(p_ren.returncode, 0, msg=p_ren.stderr)
            rep = json.loads(p_ren.stdout)
            self.assertTrue(rep["ok"])
            self.assertIn("warnings", rep)
            self.assertGreater(rep["docx_size_kb"], 15.0)
            self.assertGreater(rep["pdf_size_kb"], 20.0)
            self.assertGreaterEqual(rep["pdf_page_count"], 1)
            self.assertGreaterEqual(rep["pdf_bookmarks"], 3)
            self.assertTrue(rep["preview_sheet_path"] and Path(rep["preview_sheet_path"]).is_file())
            self.assertTrue(rep["md_path"] and Path(rep["md_path"]).is_file())

            # Validate embedded images inside DOCX & TOC bookmarks inside PDF
            doc_obj = docx.Document(rep["docx_path"])
            img_rels = [r for r in doc_obj.part.rels.values() if "image" in r.reltype]
            self.assertEqual(len(img_rels), 3)

            with pymupdf.open(rep["pdf_path"]) as pdf_doc:
                self.assertEqual(len(pdf_doc), rep["pdf_page_count"])
                self.assertGreaterEqual(len(pdf_doc.get_toc()), 3)

            # 5. Record factual runtime & context-budget benchmark snapshot
            benchmark = {
                "timestamp": int(time.time()),
                "python_version": sys.version.split()[0],
                "stages_ms": {
                    "probe_ms": probe_ms,
                    "extract_pass1_ms": extract_pass1_ms,
                    "extract_pass2_cached_ms": extract_pass2_cached_ms,
                    "render_docx_pdf_md_ms": render_ms,
                },
                "context_budget": {
                    "frames_kept": m1["kept_count"],
                    "vision_calls_before_contact_sheet": m1["kept_count"] + rep["pdf_page_count"],
                    "vision_calls_with_sheets": 2,
                    "note_payload_chars": len(payload_text),
                    "estimated_payload_tokens": max(1, len(payload_text) // 2),
                },
                "artifacts": {
                    "docx_size_kb": rep["docx_size_kb"],
                    "pdf_size_kb": rep["pdf_size_kb"],
                    "pdf_page_count": rep["pdf_page_count"],
                    "pdf_bookmarks": rep["pdf_bookmarks"],
                    "pdf_channel": rep["pdf_channel"],
                },
            }
            bench_path = get_noteeasy_home() / "benchmark_last.json"
            bench_path.write_text(json.dumps(benchmark, ensure_ascii=False, indent=2), encoding="utf-8")
            self.assertTrue(bench_path.is_file())


if __name__ == "__main__":
    unittest.main()
