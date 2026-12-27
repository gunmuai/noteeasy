#!/usr/bin/env python3
"""3-tier keyframe text & formula recognizer for text-only LLMs (e.g. DeepSeek-V3 / R1).

Cascade priority when extracting visual text from lecture slides / chalkboards:
  1. Optional Vision VLM API (e.g. Zhipu free `glm-4v-flash`, SiliconFlow `Qwen/Qwen2.5-VL-7B-Instruct`,
     DashScope `qwen-vl-plus`, or OpenAI-compatible vision model) -> accurately transcribes handwritten
     math formulas (LaTeX), diagrams, and chalkboard text.
  2. Offline RapidOCR (`rapidocr-onnxruntime`, PaddleOCR v4 ONNX CPU) -> fast local CJK + English OCR
     across Windows / macOS / Linux with zero API keys.
  3. Zero-install OS fallback -> Windows 10/11 built-in `Windows.Media.Ocr` (WinRT) or `tesseract` CLI.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import get_logger

_LOG = get_logger("noteeasy.ocr")

VISION_PRESETS = {
    "glm": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4v-flash",
        "env_keys": ("ZHIPU_API_KEY", "GLM_API_KEY"),
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-plus",
        "env_keys": ("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
    },
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-VL-72B-Instruct",
        "env_keys": ("SILICONFLOW_API_KEY",),
    },
    "doubao": {
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-1-5-vision-pro-32k-250115",
        "env_keys": ("ARK_API_KEY", "DOUBAO_API_KEY"),
    },
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k-vision-preview",
        "env_keys": ("MOONSHOT_API_KEY", "KIMI_API_KEY"),
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "env_keys": ("OPENAI_API_KEY",),
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "env_keys": ("GEMINI_API_KEY",),
    },
}

_RAPID_OCR_INSTANCE = None


def detect_available_ocr_backends() -> list[str]:
    backends: list[str] = []
    try:
        import rapidocr_onnxruntime  # noqa: F401

        backends.append("rapidocr_onnx")
    except ImportError:
        pass
    except Exception as exc:
        _LOG.warning("rapidocr_onnxruntime import check failed: %s", exc)
    if platform.system() == "Windows":
        backends.append("windows_winrt_ocr")
    if shutil.which("tesseract"):
        backends.append("tesseract_cli")
    for name, cfg in VISION_PRESETS.items():
        if any(os.environ.get(k) for k in cfg["env_keys"]):
            backends.append(f"vlm_api:{name}({cfg['model']})")
    return backends


def _ocr_with_vlm(
    image_path: Path,
    provider: str,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> tuple[str | None, str | None]:
    preset = VISION_PRESETS.get(provider.lower(), {})
    resolved_url = (base_url or preset.get("base_url") or "").rstrip("/")
    resolved_model = model or preset.get("model") or ""
    resolved_key = api_key
    if not resolved_key:
        for env_name in preset.get("env_keys", ()):
            if os.environ.get(env_name):
                resolved_key = os.environ[env_name]
                break

    if not (resolved_url and resolved_model and resolved_key):
        return None, None

    mime, _ = mimetypes.guess_type(str(image_path))
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    data_uri = f"data:{mime or 'image/jpeg'};base64,{b64}"

    body = {
        "model": resolved_model,
        "temperature": 0.1,
        "max_tokens": 600,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "请精准提取这张网课截图中的全部核心板书/PPT文字、数学公式（转为LaTeX）与图表结构含义。"
                            "若只是讲师纯人像或无实质知识点的过渡画面，仅回复“【无实质板书内容】”。保持紧凑，不要寒暄。"
                        ),
                    },
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ],
    }
    req = urllib.request.Request(
        f"{resolved_url}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {resolved_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=35) as resp:
        res_json = json.loads(resp.read().decode("utf-8", errors="replace"))
    content = (
        ((res_json.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    ).strip()
    if content:
        return content, f"vlm:{provider}:{resolved_model}"
    return None, None


def _ocr_with_rapidocr(image_path: Path, warnings: list[str] | None = None) -> tuple[str | None, str | None]:
    global _RAPID_OCR_INSTANCE
    try:
        from rapidocr_onnxruntime import RapidOCR

        if _RAPID_OCR_INSTANCE is None:
            _RAPID_OCR_INSTANCE = RapidOCR()
        result, _ = _RAPID_OCR_INSTANCE(str(image_path))
        if not result:
            return "", "rapidocr_onnx"
        lines = [str(item[1]).strip() for item in result if len(item) >= 3 and float(item[2]) >= 0.45 and str(item[1]).strip()]
        return "\n".join(lines), "rapidocr_onnx"
    except ImportError:
        return None, None
    except Exception as exc:
        msg = f"rapidocr_onnx 执行失败: {exc}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
        return None, None


def _ocr_with_windows_winrt(image_path: Path, warnings: list[str] | None = None) -> tuple[str | None, str | None]:
    if platform.system() != "Windows":
        return None, None
    escaped = str(image_path.resolve()).replace("'", "''")
    ps_code = f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }})[0]
Function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{escaped}')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {{ $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language('zh-Hans-CN'))) }}
$res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $res.Lines) {{ Write-Output $line.Text }}
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            return (proc.stdout or "").strip(), "windows_winrt_ocr"
        msg = f"windows_winrt_ocr 返回非零退出码 ({proc.returncode}): {(proc.stderr or '').strip()[:160]}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
    except Exception as exc:
        msg = f"windows_winrt_ocr 执行异常: {exc}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
    return None, None


def _ocr_with_tesseract(image_path: Path, warnings: list[str] | None = None) -> tuple[str | None, str | None]:
    tess = shutil.which("tesseract")
    if not tess:
        return None, None
    try:
        proc = subprocess.run(
            [tess, str(image_path), "stdout", "-l", "chi_sim+eng"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            return (proc.stdout or "").strip(), "tesseract_cli"
        msg = f"tesseract 执行失败 ({proc.returncode}): {(proc.stderr or '').strip()[:160]}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
    except Exception as exc:
        msg = f"tesseract 执行异常: {exc}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
    return None, None


def recognize_frame_text(
    image_path: Path,
    vision_provider: str | None = None,
    vision_api_key: str | None = None,
    vision_base_url: str | None = None,
    vision_model: str | None = None,
) -> dict:
    """Extract text/formulas from a keyframe image using the best available VLM or local OCR engine."""
    warnings: list[str] = []
    if vision_provider:
        try:
            txt, eng = _ocr_with_vlm(
                image_path,
                provider=vision_provider,
                api_key=vision_api_key,
                base_url=vision_base_url,
                model=vision_model,
            )
            if txt is not None:
                return {"ocr_text": txt, "ocr_engine": eng, "warnings": warnings}
        except Exception as exc:
            msg = f"VLM ({vision_provider}) 识别失败，降级本地 OCR: {exc}"
            _LOG.warning(msg)
            warnings.append(msg)

    for fn in (_ocr_with_rapidocr, _ocr_with_windows_winrt, _ocr_with_tesseract):
        txt, eng = fn(image_path, warnings=warnings)
        if txt is not None:
            res = {"ocr_text": txt, "ocr_engine": eng}
            if warnings:
                res["ocr_warnings"] = warnings
            return res

    return {"ocr_text": "", "ocr_engine": "none", "ocr_warnings": warnings}
