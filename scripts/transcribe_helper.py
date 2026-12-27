#!/usr/bin/env python3
"""Lightweight remote audio-stream speech-to-text (ASR) fallback for no-subtitle lectures.

Instead of downloading a 500 MB video when a lecture has no subtitles:
  1. Streams ONLY the low-bitrate audio track via FFmpeg into a compact 16kHz mono 24kbps MP3
     (~10 MB for a 60-minute lecture), optionally segmented into 10-minute chunks.
  2. Transcribes into timestamped `[MM:SS]` segments via:
     - Local offline `faster-whisper` (if installed, zero API key!)
     - Or any OpenAI-compatible `/audio/transcriptions` API, including SiliconFlow's free
       `FunAudioLLM/SenseVoiceSmall` (`SILICONFLOW_API_KEY`), Groq `whisper-large-v3-turbo`
       (`GROQ_API_KEY`), or OpenAI `whisper-1` (`OPENAI_API_KEY`).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import find_ffmpeg, format_ffmpeg_headers, format_timestamp, get_asr_python_executable

ASR_API_PRESETS = {
    "siliconflow": {
        "url": "https://api.siliconflow.cn/v1/audio/transcriptions",
        "model": "FunAudioLLM/SenseVoiceSmall",
        "env_keys": ("SILICONFLOW_API_KEY",),
    },
    "groq": {
        "url": "https://api.groq.com/openai/v1/audio/transcriptions",
        "model": "whisper-large-v3-turbo",
        "env_keys": ("GROQ_API_KEY",),
    },
    "openai": {
        "url": "https://api.openai.com/v1/audio/transcriptions",
        "model": "whisper-1",
        "env_keys": ("OPENAI_API_KEY",),
    },
}


def detect_available_asr_backends() -> list[str]:
    backends: list[str] = []
    try:
        import faster_whisper  # noqa: F401

        backends.append("faster_whisper_local")
    except Exception:
        ext_py = get_asr_python_executable()
        if ext_py:
            backends.append(f"faster_whisper_venv({ext_py})")
    for name, cfg in ASR_API_PRESETS.items():
        if any(os.environ.get(k) for k in cfg["env_keys"]):
            backends.append(f"asr_api:{name}({cfg['model']})")
    return backends


def _dump_compact_audio_chunks(
    audio_url: str,
    headers: dict[str, str],
    out_dir: Path,
    chunk_sec: int = 600,
    max_duration_sec: float = 7200.0,
) -> list[tuple[float, Path]]:
    """Stream remote audio directly into compact 24kbps mono MP3 chunks via FFmpeg segment muxer."""
    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg not available for remote audio extraction")

    chunks_dir = out_dir / "asr_chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(chunks_dir / "chunk_%03d.mp3")

    is_http = audio_url.startswith(("http://", "https://"))
    hdr_str = format_ffmpeg_headers(headers)

    cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y"]
    if is_http and ".m3u8" not in audio_url.lower():
        cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1"])
    if hdr_str and is_http:
        cmd.extend(["-headers", hdr_str])

    cmd.extend(
        [
            "-i",
            audio_url,
            "-t",
            str(int(max_duration_sec)),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "24k",
            "-f",
            "segment",
            "-segment_time",
            str(chunk_sec),
            pattern,
        ]
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    files = sorted(chunks_dir.glob("chunk_*.mp3"))
    if proc.returncode != 0 and not files:
        raise RuntimeError(f"Audio stream extraction failed: {(proc.stderr or '').strip()[:300]}")
    return [(idx * float(chunk_sec), f) for idx, f in enumerate(files) if f.stat().st_size > 256]


def _transcribe_local_faster_whisper(chunks: list[tuple[float, Path]], model_size: str = "base") -> list[dict]:
    from faster_whisper import WhisperModel

    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments_out: list[dict] = []
    for offset_sec, audio_file in chunks:
        segs, _ = model.transcribe(str(audio_file), beam_size=3, vad_filter=True)
        for s in segs:
            txt = (s.text or "").strip()
            if txt:
                segments_out.append(
                    {
                        "start": round(offset_sec + float(s.start), 2),
                        "end": round(offset_sec + float(s.end), 2),
                        "text": txt,
                    }
                )
    return segments_out


def _multipart_post_audio(
    endpoint_url: str,
    api_key: str,
    model_name: str,
    audio_file: Path,
    response_format: str = "verbose_json",
) -> dict:
    boundary = f"----NoteEasyBoundary{uuid.uuid4().hex}"
    crlf = b"\r\n"
    body = bytearray()

    def _add_field(name: str, val: str) -> None:
        body.extend(f"--{boundary}".encode("ascii") + crlf)
        body.extend(f'Content-Disposition: form-data; name="{name}"'.encode("ascii") + crlf + crlf)
        body.extend(val.encode("utf-8") + crlf)

    _add_field("model", model_name)
    _add_field("response_format", response_format)

    body.extend(f"--{boundary}".encode("ascii") + crlf)
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{audio_file.name}"'.encode("utf-8") + crlf
    )
    body.extend(b"Content-Type: audio/mpeg" + crlf + crlf)
    body.extend(audio_file.read_bytes() + crlf)
    body.extend(f"--{boundary}--".encode("ascii") + crlf)

    req = urllib.request.Request(
        endpoint_url,
        data=bytes(body),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except Exception:
        return {"text": raw.strip()}


def _transcribe_via_api(
    chunks: list[tuple[float, Path]],
    provider: str,
    api_key: str | None = None,
) -> list[dict]:
    cfg = ASR_API_PRESETS[provider]
    key = api_key
    if not key:
        for env_name in cfg["env_keys"]:
            if os.environ.get(env_name):
                key = os.environ[env_name]
                break
    if not key:
        raise RuntimeError(f"Missing API key for ASR provider '{provider}'")

    # SenseVoiceSmall uses standard 'json' format; Whisper endpoints support 'verbose_json' timestamps
    resp_fmt = "json" if provider == "siliconflow" else "verbose_json"
    segments_out: list[dict] = []

    for offset_sec, audio_file in chunks:
        res = _multipart_post_audio(cfg["url"], key, cfg["model"], audio_file, response_format=resp_fmt)
        if isinstance(res.get("segments"), list) and res["segments"]:
            for seg in res["segments"]:
                txt = str(seg.get("text") or "").strip()
                if txt:
                    segments_out.append(
                        {
                            "start": round(offset_sec + float(seg.get("start", 0.0)), 2),
                            "end": round(offset_sec + float(seg.get("end", 0.0)), 2),
                            "text": txt,
                        }
                    )
        else:
            full_txt = str(res.get("text") or "").strip()
            if full_txt:
                # Split long chunk text into approximate timed sentences across the chunk window
                parts = [p.strip() for p in full_txt.replace("。", "。\n").replace(". ", ".\n").splitlines() if p.strip()]
                step = 600.0 / max(1, len(parts))
                for idx, part in enumerate(parts):
                    st = offset_sec + idx * step
                    segments_out.append({"start": round(st, 1), "end": round(st + step, 1), "text": part})

    return segments_out


def _transcribe_via_external_venv(
    chunks: list[tuple[float, Path]],
    ext_python: str,
    model_size: str = "base",
) -> list[dict]:
    """Run faster-whisper inside an isolated Python (e.g. 3.12) venv configured via NOTEEASY_ASR_PYTHON."""
    spec = [[offset, str(p)] for offset, p in chunks]
    worker_code = (
        "import json, sys; from faster_whisper import WhisperModel; "
        "spec = json.loads(sys.stdin.read()); "
        "m = WhisperModel(sys.argv[1], device='cpu', compute_type='int8'); out = []; "
        "for off, fp in spec:\n"
        "  segs, _ = m.transcribe(fp, beam_size=3, vad_filter=True)\n"
        "  for s in segs:\n"
        "    t = (s.text or '').strip()\n"
        "    if t: out.append({'start': round(off + float(s.start), 2), 'end': round(off + float(s.end), 2), 'text': t})\n"
        "print(json.dumps(out, ensure_ascii=False))"
    )
    proc = subprocess.run(
        [ext_python, "-c", worker_code, model_size],
        input=json.dumps(spec),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"External ASR venv failed: {(proc.stderr or '').strip()[:300]}")
    return json.loads(proc.stdout.strip() or "[]")


def transcribe_remote_audio(
    audio_url: str,
    headers: dict[str, str],
    provider: str = "auto",
    api_key: str | None = None,
    chunk_sec: int = 300,
    max_duration_sec: float = 5400.0,
) -> tuple[list[dict], str | None]:
    """Stream compact audio and return (segments, engine_used) without downloading the video."""
    selected_mode: str | None = None
    ext_py = get_asr_python_executable()
    if provider != "auto":
        selected_mode = provider
    else:
        for p_name, cfg in ASR_API_PRESETS.items():
            if any(os.environ.get(k) for k in cfg["env_keys"]):
                selected_mode = p_name
                break
        if not selected_mode:
            try:
                import faster_whisper  # noqa: F401

                selected_mode = "local"
            except Exception:
                if ext_py:
                    selected_mode = "local_venv"
                else:
                    return [], None

    with tempfile.TemporaryDirectory(prefix="noteeasy_asr_") as tmp_dir:
        chunks = _dump_compact_audio_chunks(
            audio_url,
            headers=headers,
            out_dir=Path(tmp_dir),
            chunk_sec=chunk_sec,
            max_duration_sec=max_duration_sec,
        )
        if not chunks:
            return [], None

        if selected_mode == "local":
            try:
                return _transcribe_local_faster_whisper(chunks), "faster_whisper_local"
            except ImportError:
                if ext_py:
                    return _transcribe_via_external_venv(chunks, ext_py), "faster_whisper_venv"
                raise
        if selected_mode == "local_venv" and ext_py:
            return _transcribe_via_external_venv(chunks, ext_py), "faster_whisper_venv"
        return _transcribe_via_api(chunks, provider=selected_mode, api_key=api_key), f"asr_api:{selected_mode}"
