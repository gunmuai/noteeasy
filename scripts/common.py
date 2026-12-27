#!/usr/bin/env python3
"""Shared utilities for NoteEasy scripts (FFmpeg, browser, platform & URL helpers)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_CONFIG_WARNINGS: list[str] = []


def get_logger(name: str = "noteeasy") -> logging.Logger:
    """Return a structured stderr logger (never pollutes JSON on stdout)."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("[%(name)s %(levelname)s] %(message)s"))
        logger.addHandler(handler)
        level_name = os.environ.get("NOTEEASY_LOG_LEVEL", "WARNING").upper()
        logger.setLevel(getattr(logging, level_name, logging.WARNING))
    return logger


_LOG = get_logger("noteeasy.common")


def _load_local_config() -> dict:
    cfg_file = REPO_ROOT / "noteeasy.local.json"
    if cfg_file.is_file():
        try:
            return json.loads(cfg_file.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            msg = f"读取本地配置文件 {cfg_file.name} 失败，已忽略配置: {exc}"
            LOCAL_CONFIG_WARNINGS.append(msg)
            _LOG.warning(msg)
            return {}
    return {}


LOCAL_CONFIG = _load_local_config()

# Redirect Python tempfile directory off C: drive whenever temp_dir is configured in noteeasy.local.json
if LOCAL_CONFIG.get("temp_dir"):
    _custom_tmp = Path(LOCAL_CONFIG["temp_dir"]).expanduser()
    try:
        _custom_tmp.mkdir(parents=True, exist_ok=True)
        os.environ["TMP"] = str(_custom_tmp)
        os.environ["TEMP"] = str(_custom_tmp)
        tempfile.tempdir = str(_custom_tmp)
    except Exception as exc:
        msg = f"重定向临时目录至 {_custom_tmp} 失败: {exc}"
        LOCAL_CONFIG_WARNINGS.append(msg)
        _LOG.warning(msg)

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def configure_stdio_utf8() -> None:
    """Ensure UTF-8 stdout/stderr on Windows terminals so CJK JSON/logs never garble."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError, AttributeError) as exc:
                _LOG.debug("Skipping stdio UTF-8 reconfigure for %s: %s", stream_name, exc)


def get_noteeasy_home() -> Path:
    custom = os.environ.get("NOTEEASY_HOME") or LOCAL_CONFIG.get("home_dir")
    base = Path(custom).expanduser() if custom else (Path.home() / ".noteeasy")
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_default_output_dir() -> Path:
    custom = os.environ.get("NOTEEASY_OUTPUT_DIR") or LOCAL_CONFIG.get("default_output_dir")
    base = Path(custom).expanduser() if custom else (REPO_ROOT / "output")
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_bilibili_cookie_path() -> Path:
    cookie_dir = get_noteeasy_home() / "cookies"
    cookie_dir.mkdir(parents=True, exist_ok=True)
    return cookie_dir / "bilibili.txt"


def parse_time_range(raw: str | None) -> tuple[float, float] | None:
    """Parse clip slice string like '10:00-25:00' or '600-1500' into (start_sec, end_sec)."""
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    if "-" not in text:
        raise ValueError(f"时间区间格式应为 START-END（如 10:00-25:00），收到: {raw}")
    left, right = text.split("-", 1)
    start_s = parse_timestamp(left)
    end_s = parse_timestamp(right)
    if end_s <= start_s:
        raise ValueError(f"时间区间结束时间必须大于开始时间: {raw}")
    return round(start_s, 2), round(end_s, 2)


def emit_progress(stage: str, current: int, total: int, detail: str = "", eta_sec: float | None = None) -> None:
    """Emit structured real-time progress to stderr (never pollutes stdout JSON)."""
    pct = int(round((current / float(max(1, total))) * 100))
    eta_str = f" | ETA {eta_sec:.1f}s" if (eta_sec is not None and eta_sec >= 0.1) else ""
    extra = f" | {detail}" if detail else ""
    try:
        sys.stderr.write(f"[NoteEasy {stage}] {current}/{total} ({pct}%){eta_str}{extra}\n")
        sys.stderr.flush()
    except OSError:
        pass


def build_video_cache_key(
    url: str,
    page: int | None = None,
    time_range: tuple[float, float] | None = None,
) -> str:
    """Build a stable, filesystem-safe cache key from video platform + ID + part number + optional slice range."""
    plat = detect_platform(url)
    parsed = urlparse(url)
    qs = dict(parse_qsl(parsed.query))
    range_suffix = f"_r{int(time_range[0])}-{int(time_range[1])}" if time_range else ""

    if plat == "bilibili":
        m = re.search(r"(BV[0-9A-Za-z]{10}|av\d+)", url, re.IGNORECASE)
        vid = m.group(1) if m else hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
        p_num = page if page is not None else (int(qs["p"]) if qs.get("p", "").isdigit() else 1)
        return f"bilibili_{vid}_p{p_num}{range_suffix}"

    if plat == "youtube":
        vid = qs.get("v")
        if not vid and "youtu.be" in (parsed.netloc or "").lower():
            vid = parsed.path.strip("/").split("/")[0]
        if not vid:
            m = re.search(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{6,})", parsed.path)
            vid = m.group(1) if m else hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
        return f"youtube_{vid}{range_suffix}"

    digest = hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:12]
    suffix = f"_p{page}" if page is not None else ""
    return f"{plat}_{digest}{suffix}{range_suffix}"


def get_job_cache_dir(
    url: str,
    page: int | None = None,
    time_range: tuple[float, float] | None = None,
) -> Path:
    """Return deterministic staged cache directory for a given video (and episode/part/range)."""
    job_dir = get_noteeasy_home() / "jobs" / build_video_cache_key(url, page=page, time_range=time_range)
    job_dir.mkdir(parents=True, exist_ok=True)
    return job_dir


def is_stream_url_fresh(probe_data: dict, max_age_sec: int = 3600, min_ttl_sec: int = 180) -> bool:
    """Verify cached CDN stream_url is still valid (checks signed deadline/expire params + probe age)."""
    stream_url = str(probe_data.get("stream_url") or "")
    if not stream_url:
        return False

    now = time.time()
    qs = dict(parse_qsl(urlparse(stream_url).query))
    for ttl_key in ("deadline", "expire", "expires", "exp"):
        raw_val = qs.get(ttl_key)
        if raw_val and raw_val.isdigit():
            exp_ts = int(raw_val)
            # Only treat as Unix epoch seconds if > 1_600_000_000
            if exp_ts > 1_600_000_000:
                return (exp_ts - now) > min_ttl_sec

    probed_at = probe_data.get("probed_at")
    if isinstance(probed_at, (int, float)):
        return (now - float(probed_at)) < max_age_sec
    return False


def get_asr_python_executable() -> str | None:
    """Optional external Python (e.g. a Python 3.12 venv) configured for local faster-whisper ASR."""
    custom = os.environ.get("NOTEEASY_ASR_PYTHON") or LOCAL_CONFIG.get("asr_python")
    if custom and Path(custom).is_file():
        return str(Path(custom).resolve())
    return None


def find_ffmpeg() -> str | None:
    """Locate FFmpeg binary from env override, system PATH, or imageio-ffmpeg bundle."""
    env_bin = os.environ.get("NOTEEASY_FFMPEG")
    if env_bin and Path(env_bin).is_file():
        return str(Path(env_bin).resolve())

    which_bin = shutil.which("ffmpeg")
    if which_bin:
        return which_bin

    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).is_file():
            return bundled
    except Exception as exc:
        _LOG.debug("imageio_ffmpeg lookup skipped: %s", exc)

    return None


def find_chromium_browser() -> str | None:
    """Locate a local Chromium-based browser (Edge / Chrome / Chromium) for headless PDF & media sniffing."""
    env_browser = os.environ.get("NOTEEASY_BROWSER")
    if env_browser and Path(env_browser).is_file():
        return str(Path(env_browser).resolve())

    system = platform.system()
    candidates: list[str] = []

    if system == "Windows":
        prog_files = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_paths = [
            r"Microsoft\Edge\Application\msedge.exe",
            r"Google\Chrome\Application\chrome.exe",
            r"Chromium\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ]
        for root in prog_files:
            if not root:
                continue
            for rel in rel_paths:
                candidates.append(str(Path(root) / rel))
    elif system == "Darwin":
        candidates.extend(
            [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            ]
        )

    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "microsoft-edge-stable",
        "msedge",
        "chrome",
    ):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    for path_str in candidates:
        if path_str and Path(path_str).is_file():
            return path_str

    return None


def detect_platform(url: str) -> str:
    """Classify input URL platform."""
    lower = url.lower()
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()

    if any(path.endswith(ext) for ext in (".mp4", ".m3u8", ".mkv", ".webm", ".mov", ".flv")):
        return "direct_media"
    if "bilibili.com" in host or "b23.tv" in host or "bilivideo." in host:
        return "bilibili"
    if "youtube.com" in host or "youtu.be" in host:
        return "youtube"
    if any(
        domain in host
        for domain in (
            "icourse163.org",
            "xuetangx.com",
            "chaoxing.com",
            "zhihuishu.com",
            "coursera.org",
            "edx.org",
            "mooc.",
            ".edu.cn",
            ".edu",
        )
    ) or "mooc" in lower:
        return "mooc"
    return "generic"


def default_headers_for_url(url: str, referer_override: str | None = None) -> dict[str, str]:
    """Return appropriate anti-hotlink HTTP headers for a target URL."""
    headers: dict[str, str] = {"User-Agent": DEFAULT_UA}
    if referer_override:
        headers["Referer"] = referer_override
        return headers

    plat = detect_platform(url)
    parsed = urlparse(url)
    if plat == "bilibili":
        headers["Referer"] = "https://www.bilibili.com/"
        headers["Origin"] = "https://www.bilibili.com"
    elif parsed.scheme in ("http", "https") and parsed.netloc:
        headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
    return headers


def format_ffmpeg_headers(headers: dict[str, str]) -> str:
    """Format HTTP header dict for FFmpeg -headers flag (CRLF-terminated lines)."""
    if not headers:
        return ""
    lines = [f"{k}: {v}" for k, v in headers.items() if v]
    return "\r\n".join(lines) + "\r\n"


def format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def parse_timestamp(raw: str | int | float) -> float:
    """Parse seconds ('125.5') or 'MM:SS' / 'HH:MM:SS' into float seconds."""
    if isinstance(raw, (int, float)):
        return max(0.0, float(raw))
    text = str(raw).strip()
    if not text:
        raise ValueError("Empty timestamp")
    if ":" not in text:
        return max(0.0, float(text))
    parts = [float(p) for p in text.split(":")]
    if len(parts) == 2:
        return max(0.0, parts[0] * 60.0 + parts[1])
    if len(parts) == 3:
        return max(0.0, parts[0] * 3600.0 + parts[1] * 60.0 + parts[2])
    raise ValueError(f"Unsupported timestamp format: {raw}")


def build_jump_url(webpage_url: str, seconds: float) -> str:
    """Build a clickable deep-link URL jumping straight to the target second."""
    if not webpage_url or not webpage_url.startswith(("http://", "https://")):
        return webpage_url or ""

    sec = max(0, int(round(seconds)))
    parsed = urlparse(webpage_url)
    host = (parsed.netloc or "").lower()
    query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))

    if "bilibili.com" in host:
        query_items["t"] = str(sec)
        new_query = urlencode(query_items, doseq=True)
        return urlunparse(parsed._replace(query=new_query))

    if "youtube.com" in host or "youtu.be" in host:
        query_items["t"] = f"{sec}s"
        new_query = urlencode(query_items, doseq=True)
        return urlunparse(parsed._replace(query=new_query))

    # Generic / MOOC fallback using standard HTML5 Media Fragment URI
    frag = f"t={sec}"
    return urlunparse(parsed._replace(fragment=frag))


def safe_slug(text: str, max_len: int = 64) -> str:
    """Sanitize title into a cross-platform safe filename while keeping CJK characters."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (text or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if not cleaned:
        return "noteeasy_notes"
    return cleaned[:max_len].strip(" ._")
