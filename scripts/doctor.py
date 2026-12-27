#!/usr/bin/env python3
"""Environment diagnostics and self-check tool for NoteEasy."""

from __future__ import annotations

import argparse
import importlib
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    configure_stdio_utf8,
    find_chromium_browser,
    find_ffmpeg,
    get_bilibili_cookie_path,
)
from ocr_helper import detect_available_ocr_backends
from transcribe_helper import detect_available_asr_backends

REQUIRED_PACKAGES = [
    ("yt_dlp", "yt-dlp", True),
    ("imageio_ffmpeg", "imageio-ffmpeg", True),
    ("PIL", "Pillow", True),
    ("docx", "python-docx", True),
    ("pymupdf", "PyMuPDF", False),
    ("qrcode", "qrcode", False),
    ("rapidocr_onnxruntime", "rapidocr-onnxruntime", False),
]


def check_ffmpeg_https(ffmpeg_bin: str | None) -> dict:
    if not ffmpeg_bin:
        return {"available": False, "path": None, "https_protocol": False, "version": None}
    try:
        ver_proc = subprocess.run(
            [ffmpeg_bin, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        )
        first_line = (ver_proc.stdout or "").splitlines()[0] if ver_proc.stdout else ""
        proto_proc = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-protocols"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        )
        protos = (proto_proc.stdout or "").lower()
        has_https = "https" in protos and "http" in protos
        return {
            "available": True,
            "path": ffmpeg_bin,
            "https_protocol": has_https,
            "version": first_line.strip(),
        }
    except Exception as exc:
        return {
            "available": False,
            "path": ffmpeg_bin,
            "https_protocol": False,
            "error": str(exc),
        }


def check_bilibili_cookie() -> dict:
    cookie_path = get_bilibili_cookie_path()
    if not cookie_path.is_file():
        return {"cached": False, "path": str(cookie_path), "has_sessdata": False}
    try:
        content = cookie_path.read_text(encoding="utf-8", errors="ignore")
        has_sess = "SESSDATA" in content
        return {
            "cached": True,
            "path": str(cookie_path),
            "has_sessdata": has_sess,
        }
    except Exception as exc:
        return {"cached": False, "path": str(cookie_path), "error": str(exc)}


def run_diagnostics(auto_install: bool = False) -> dict:
    missing_pip: list[str] = []
    pkg_report: list[dict] = []

    for mod_name, pip_name, required in REQUIRED_PACKAGES:
        try:
            importlib.import_module(mod_name)
            pkg_report.append(
                {"module": mod_name, "package": pip_name, "required": required, "installed": True}
            )
        except Exception:
            if required:
                missing_pip.append(pip_name)
            pkg_report.append(
                {"module": mod_name, "package": pip_name, "required": required, "installed": False}
            )

    if auto_install and missing_pip:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", *missing_pip])
        return run_diagnostics(auto_install=False)

    ffmpeg_info = check_ffmpeg_https(find_ffmpeg())
    chromium_bin = find_chromium_browser()
    soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
    pymupdf_ok = any(p["module"] == "pymupdf" and p["installed"] for p in pkg_report)

    pdf_channels: list[str] = []
    if chromium_bin:
        pdf_channels.append(f"chromium_headless ({chromium_bin})")
    if platform.system() == "Windows":
        pdf_channels.append("windows_office_or_wps_com")
    if soffice_bin:
        pdf_channels.append(f"libreoffice ({soffice_bin})")
    if pymupdf_ok:
        pdf_channels.append("pymupdf_story_fallback")

    all_required_ok = (
        all(p["installed"] for p in pkg_report if p["required"])
        and ffmpeg_info["available"]
        and ffmpeg_info["https_protocol"]
        and len(pdf_channels) > 0
    )

    return {
        "ready": all_required_ok,
        "python": {
            "executable": sys.executable,
            "version": platform.python_version(),
            "platform": f"{platform.system()} {platform.release()}",
        },
        "packages": pkg_report,
        "ffmpeg": ffmpeg_info,
        "pdf_channels": pdf_channels,
        "ocr_backends": detect_available_ocr_backends(),
        "asr_backends": detect_available_asr_backends(),
        "bilibili_session": check_bilibili_cookie(),
    }


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="NoteEasy environment doctor")
    parser.add_argument("--json", action="store_true", help="Output structured JSON report")
    parser.add_argument(
        "--install", action="store_true", help="Automatically pip install missing required packages"
    )
    args = parser.parse_args()

    report = run_diagnostics(auto_install=args.install)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "READY" if report["ready"] else "INCOMPLETE"
        print(f"[NoteEasy Doctor] Status: {status}")
        print(f"  Python   : {report['python']['version']} ({report['python']['executable']})")
        ff = report["ffmpeg"]
        print(f"  FFmpeg   : {'OK' if ff['available'] else 'MISSING'} -> {ff.get('path')}")
        print(f"  HTTPS/Range: {'OK' if ff.get('https_protocol') else 'NO'}")
        print(f"  PDF Modes: {', '.join(report['pdf_channels']) or 'NONE'}")
        print(f"  OCR Modes: {', '.join(report['ocr_backends']) or 'NONE (vision LLM only)'}")
        print(f"  ASR Modes: {', '.join(report['asr_backends']) or 'Optional (configure SILICONFLOW_API_KEY or install faster-whisper)'}")
        bili = report["bilibili_session"]
        bili_msg = (
            f"Cached ({bili['path']})"
            if bili.get("has_sessdata")
            else "Guest mode (run auth_bilibili.py to unlock Bilibili 1080P & AI subtitles)"
        )
        print(f"  Bilibili : {bili_msg}")
        for pkg in report["packages"]:
            mark = "OK" if pkg["installed"] else ("MISSING (required)" if pkg["required"] else "optional")
            print(f"  Package  : {pkg['package']:<16} {mark}")

    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
