#!/usr/bin/env python3
"""Standalone & Dual-Model Collaborative CLI for NoteEasy (DeepSeek / GLM / Qwen / Doubao / Kimi / OpenAI / Gemini).

Allows running NoteEasy end-to-end from a single terminal command or backend script using any mainstream LLM API:
  - Multimodal single-model mode: e.g. `--provider glm --model glm-4v-plus`, `--provider qwen --model qwen-vl-max`,
    `--provider gemini`, `--provider openai`.
  - Pure-text + Offline OCR mode: e.g. `--provider deepseek --model deepseek-chat` (automatically extracts slide/board
    text via RapidOCR / OS OCR and feeds transcript + timestamped OCR text to DeepSeek!).
  - Dual-Model Collaborative mode (Best cost/quality for Chinese lectures!):
    e.g. `--provider deepseek --vision-provider glm` -> uses Zhipu's free `glm-4v-flash` (or Qwen-VL) to transcribe
    handwritten chalkboard formulas & diagrams, then uses `deepseek-chat` / `deepseek-reasoner` to write high-density notes!
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import configure_stdio_utf8, get_default_output_dir, get_job_cache_dir

SCRIPTS_DIR = Path(__file__).resolve().parent

LLM_PRESETS = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "vision": False,
        "env_keys": ("DEEPSEEK_API_KEY",),
    },
    "glm": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4v-plus",
        "vision": True,
        "env_keys": ("ZHIPU_API_KEY", "GLM_API_KEY"),
    },
    "glm-text": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-plus",
        "vision": False,
        "env_keys": ("ZHIPU_API_KEY", "GLM_API_KEY"),
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-max",
        "vision": True,
        "env_keys": ("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
    },
    "qwen-text": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-max",
        "vision": False,
        "env_keys": ("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
    },
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V3",
        "vision": False,
        "env_keys": ("SILICONFLOW_API_KEY",),
    },
    "doubao": {
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-1-5-vision-pro-32k-250115",
        "vision": True,
        "env_keys": ("ARK_API_KEY", "DOUBAO_API_KEY"),
    },
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-32k",
        "vision": False,
        "env_keys": ("MOONSHOT_API_KEY", "KIMI_API_KEY"),
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o",
        "vision": True,
        "env_keys": ("OPENAI_API_KEY",),
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "vision": True,
        "env_keys": ("GEMINI_API_KEY",),
    },
}

SYSTEM_PROMPT = """你是 NoteEasy 期末高密度笔记编撰引擎。请根据提供的视频元信息、字幕与关键帧画面（或关键帧 OCR 识别文本），输出严格合法的 JSON（不要输出任何 Markdown 代码块包裹之外的解释文字）。

【严格反冗余规范】：
1. 顶部只生成 `knowledge_map`（考前知识脉络：2~4 个一级主干 node + 简洁树状 children），绝不写空洞摘要段落，也不在文末重复堆砌大速记表。
2. `sections` 按核心知识模块组织（2~5 节），每节包含：
   - `title`: 如 "一、..."
   - `timestamp_sec`: 对应原片秒数（数字）
   - `points`: 高密度干货要点数组（支持 **加粗**、`代码`、$LaTeX行内公式$）
   - `formulas`: （可选）核心独立公式 LaTeX 字符串数组（不含 $$）
   - `code_blocks`: （可选）`[{"language": "python", "code": "..."}]`
   - `table`: （可选）`{"headers": [...], "rows": [[...]]}` 对比三线表
   - `frames`: 从提供给你的有效关键帧中选择 0~2 张真正承载板书/公式/架构图的帧：`[{"image_path": "原样填入提供的image_path", "caption": "图 N：一句话点明图意", "timestamp_label": "MM:SS"}]`（纯讲师大头照或无信息过渡帧绝不选入！）
   - `callout`: （可选，仅在真有高频考点或易错坑点时添加）`{"kind": "exam_focus" 或 "pitfall", "title": "必考重点/易错警示", "text": "..."}`
3. `quiz`: 文末 2~3 道典型考前自测题 `[{"question": "...", "answer": "..."}]`。
"""


def _extract_json_object(raw: str) -> dict:
    cleaned = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def call_chat_completion(
    base_url: str,
    api_key: str,
    model: str,
    user_text: str,
    image_paths: list[Path] | None = None,
) -> dict:
    if image_paths:
        content: list[dict] = [{"type": "text", "text": user_text}]
        for img_p in image_paths[:8]:
            mime, _ = mimetypes.guess_type(str(img_p))
            b64 = base64.b64encode(img_p.read_bytes()).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime or 'image/jpeg'};base64,{b64}"},
                }
            )
        user_msg_content: str | list = content
    else:
        user_msg_content = user_text

    body: dict = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_msg_content},
        ],
    }
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        res_json = json.loads(resp.read().decode("utf-8", errors="replace"))
    reply = (((res_json.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    return _extract_json_object(reply)


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="End-to-end NoteEasy CLI supporting DeepSeek, GLM, Qwen, Doubao, Kimi, OpenAI, Gemini")
    parser.add_argument("--url", required=True, help="Online lecture video URL (Bilibili, YouTube, MOOC)")
    parser.add_argument(
        "--provider",
        default="deepseek",
        choices=[*LLM_PRESETS.keys(), "custom"],
        help="Primary LLM provider for synthesizing structured notes (default: deepseek)",
    )
    parser.add_argument("--model", help="Override model ID (e.g. deepseek-reasoner, glm-4v-flash, qwen-vl-max)")
    parser.add_argument("--base-url", help="Custom OpenAI-compatible API base URL")
    parser.add_argument("--api-key", help="API key (or read automatically from DEEPSEEK_API_KEY / ZHIPU_API_KEY / etc.)")
    parser.add_argument("--vision", action="store_true", help="Force multimodal image attachment on custom provider")
    parser.add_argument(
        "--vision-provider",
        choices=["glm", "qwen", "siliconflow", "doubao", "kimi", "openai", "gemini"],
        help="Optional companion Vision model (e.g. 'glm' for free glm-4v-flash) when --provider is text-only like deepseek",
    )
    parser.add_argument("--out-dir", help="Output directory for final .docx and .pdf (defaults to configured output dir)")
    parser.add_argument("--work-dir", help="Optional custom cache/work dir (defaults to video-keyed resumable cache dir)")
    parser.add_argument("--force-refresh", action="store_true", help="Ignore cached probe, frames, OCR, and note_payload.json")
    parser.add_argument("--no-quiz", action="store_true", help="Omit self-test quiz")
    args = parser.parse_args()

    preset = LLM_PRESETS.get(args.provider, {})
    base_url = args.base_url or preset.get("base_url") or ""
    model = args.model or preset.get("model") or ""
    is_vision_llm = bool(args.vision or preset.get("vision", False))
    if args.model and any(v_tok in args.model.lower() for v_tok in ("vl", "4v", "vision", "gpt-4o", "gemini")):
        is_vision_llm = True

    api_key = args.api_key
    if not api_key:
        for k in (*preset.get("env_keys", ()), "OPENAI_API_KEY"):
            if os.environ.get(k):
                api_key = os.environ[k]
                break

    if not (base_url and model and api_key):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "MISSING_API_CREDENTIALS",
                    "message": f"请提供 --api-key 或设置环境变量 {preset.get('env_keys', ('OPENAI_API_KEY',))}。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    out_dir = Path(args.out_dir).resolve() if args.out_dir else get_default_output_dir()
    work_dir = Path(args.work_dir).resolve() if args.work_dir else get_job_cache_dir(args.url)
    work_dir.mkdir(parents=True, exist_ok=True)

    payload_file = work_dir / "note_payload.json"
    if not args.force_refresh and payload_file.is_file() and payload_file.stat().st_size > 20:
        render_cmd = [
            sys.executable,
            str(SCRIPTS_DIR / "render_notes.py"),
            "--input",
            str(payload_file),
            "--out-dir",
            str(out_dir),
        ]
        if args.no_quiz:
            render_cmd.append("--no-quiz")
        subprocess.check_call(render_cmd)
        return 0

    # 1. Probe (reuses fresh video-keyed cache or refreshes only expired stream_url)
    probe_cmd = [sys.executable, str(SCRIPTS_DIR / "probe_video.py"), "--url", args.url, "--out-dir", str(work_dir)]
    if args.force_refresh:
        probe_cmd.append("--force-refresh")
    subprocess.check_call(probe_cmd)
    probe = json.loads((work_dir / "probe.json").read_text(encoding="utf-8"))

    # 2. Extract frames via FFmpeg HTTP Range (skips already-cached timestamp frames & OCR)
    ext_cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "extract_frames.py"),
        "--probe-json",
        str(work_dir / "probe.json"),
        "--max-keep",
        "8",
        "--out-dir",
        str(work_dir),
    ]
    if not probe.get("candidate_timestamps"):
        ext_cmd.append("--discover")
    if not is_vision_llm:
        ext_cmd.append("--ocr")
    if args.vision_provider:
        ext_cmd.extend(["--vision-provider", args.vision_provider])
    if args.force_refresh:
        ext_cmd.append("--force-refresh")

    subprocess.check_call(ext_cmd)
    manifest = json.loads((work_dir / "frames_manifest.json").read_text(encoding="utf-8"))
    kept_frames = manifest.get("frames") or []

    # 3. Synthesize structured note_payload.json (prefer structured digest on very long lectures to save tokens)
    transcript_text = ""
    rec_t = probe.get("recommended_transcript_file") or probe.get("transcript_path")
    if rec_t and Path(rec_t).is_file():
        transcript_text = Path(rec_t).read_text(encoding="utf-8", errors="replace")[:24000]

    frames_desc_lines = []
    for idx, fr in enumerate(kept_frames, start=1):
        ocr_snippet = (fr.get("ocr_text") or "").replace("\n", " / ")
        frames_desc_lines.append(
            f"- Frame #{idx}: timestamp_sec={fr['timestamp_sec']}, timestamp_label={fr['timestamp_label']}, "
            f"image_path={fr['image_path']}"
            + (f", 画面识别文本: {ocr_snippet}" if ocr_snippet else "")
        )

    prompt_body = (
        f"课程标题: {probe.get('title')}\n"
        f"平台: {probe.get('platform')} | 讲师: {probe.get('uploader')} | 时长: {probe.get('duration_label')}\n"
        f"原片链接: {probe.get('webpage_url')}\n"
        f"今日日期: {date.today().isoformat()}\n\n"
        f"【远程抽出的候选高清关键帧清单】:\n"
        + ("\n".join(frames_desc_lines) or "（无可用关键帧）")
        + "\n\n【视频字幕/结构化速览】:\n"
        + (transcript_text or "（该视频无字幕轨道，请依据标题与关键帧画面/OCR识别内容精炼核心知识点）")
    )

    img_attachments = [Path(fr["image_path"]) for fr in kept_frames] if is_vision_llm else None
    payload = call_chat_completion(base_url, api_key, model, prompt_body, image_paths=img_attachments)
    payload.setdefault("meta", {})
    payload["meta"].setdefault("platform", probe.get("platform", ""))
    payload["meta"].setdefault("speaker", probe.get("uploader", ""))
    payload["meta"].setdefault("duration", probe.get("duration_label", ""))
    payload["meta"].setdefault("source_url", probe.get("webpage_url", ""))

    payload_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. Render Word + PDF
    render_cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "render_notes.py"),
        "--input",
        str(payload_file),
        "--out-dir",
        str(out_dir),
    ]
    if args.no_quiz:
        render_cmd.append("--no-quiz")
    subprocess.check_call(render_cmd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
