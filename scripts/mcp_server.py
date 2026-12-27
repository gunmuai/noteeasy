#!/usr/bin/env python3
"""Zero-dependency Model Context Protocol (MCP) stdio server for NoteEasy.

Enables ANY MCP-compatible AI client — Cherry Studio, Chatbox, Cline, Roo Code,
Cursor, Claude Desktop, Trae, Windsurf, Dify, etc. — running DeepSeek, GLM,
Qwen, Doubao, Kimi, Claude, GPT, or Gemini to invoke NoteEasy natively.

Key feature for text-only models (DeepSeek-V3 / DeepSeek-R1 / GLM-4-Air):
`noteeasy_extract_frames` defaults `enable_ocr=True`, automatically returning
extracted slide/chalkboard text alongside image paths!
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent

SERVER_INFO = {
    "name": "noteeasy-mcp",
    "version": "1.3.0",
}

TOOLS_SCHEMA = [
    {
        "name": "noteeasy_prepare_video",
        "description": (
            "Recommended 1-call entrypoint: Uses deterministic video-keyed caching (resumable across interrupted runs) "
            "to probe stream/subtitles (generating a compact transcript_digest.md for long lectures), extract deduplicated "
            "1080P keyframes via FFmpeg HTTP Range (skipping cached frames), and stitch a single contact_sheet.jpg so you "
            "only make ONE read call instead of 10+ calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Online lecture URL (Bilibili, YouTube, MOOC)."},
                "page": {"type": "integer", "description": "Optional 1-based episode number (?p=N)."},
                "time_range": {"type": "string", "description": "Optional lecture slice (e.g. '10:00-25:00') to avoid processing an entire 2-hour video."},
                "stream_url": {"type": "string", "description": "Optional direct .m3u8/.mp4 override."},
                "max_keep": {"type": "integer", "description": "Max distinct keyframes to keep (default 10).", "default": 10},
                "enable_ocr": {
                    "type": "boolean",
                    "description": "Extract text from keyframes via cached OCR (recommended true for text-only models like DeepSeek).",
                    "default": True,
                },
                "auto_asr": {"type": "boolean", "description": "Run remote audio ASR if no subtitles exist.", "default": False},
                "force_refresh": {"type": "boolean", "description": "Ignore existing cache and re-run.", "default": False},
            },
            "required": ["url"],
        },
    },
    {
        "name": "noteeasy_doctor",
        "description": (
            "Check NoteEasy runtime readiness: FFmpeg HTTP Range binary, PDF rendering channels, "
            "offline OCR backends (for text-only models like DeepSeek), and cached Bilibili login session."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "auto_install": {
                    "type": "boolean",
                    "description": "Automatically pip install missing required packages if true.",
                    "default": False,
                }
            },
        },
    },
    {
        "name": "noteeasy_list_episodes",
        "description": (
            "List all episodes/parts (P1..Pn) of a multi-part Bilibili course video or YouTube lecture playlist "
            "with titles, durations, and URLs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Multi-part Bilibili video URL or YouTube playlist URL."}
            },
            "required": ["url"],
        },
    },
    {
        "name": "noteeasy_probe_video",
        "description": (
            "Step 1 of NoteEasy: Probe an online lecture URL (Bilibili, YouTube, university MOOC, or .mp4/.m3u8), "
            "resolve anti-hotlink headers and direct stream URL without downloading the video, and extract chapters & subtitles "
            "(with optional --auto-asr speech-to-text fallback when subtitles are absent)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Online video webpage URL (Bilibili, YouTube, MOOC)."},
                "out_dir": {"type": "string", "description": "Working directory path to write probe.json and transcript.txt."},
                "stream_url": {"type": "string", "description": "Optional direct .m3u8 / .mp4 stream URL override."},
                "page": {"type": "integer", "description": "Optional 1-based episode index for multi-part Bilibili videos (?p=N)."},
                "title": {"type": "string", "description": "Optional custom lecture title."},
                "auto_asr": {
                    "type": "boolean",
                    "description": "Automatically run remote audio speech-to-text if video has no subtitles.",
                    "default": False,
                },
            },
            "required": ["url", "out_dir"],
        },
    },
    {
        "name": "noteeasy_read_transcript",
        "description": (
            "Paginate through long lecture transcripts (e.g. 2-hour exam cram sessions) in MCP chat clients "
            "that do not have direct local file-reading tools."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "transcript_path": {"type": "string", "description": "Path to transcript.txt returned by noteeasy_probe_video."},
                "start_line": {"type": "integer", "description": "1-based starting line number (default 1).", "default": 1},
                "max_lines": {"type": "integer", "description": "Maximum lines to return in this page (default 250).", "default": 250},
            },
            "required": ["transcript_path"],
        },
    },
    {
        "name": "noteeasy_extract_frames",
        "description": (
            "Step 2 of NoteEasy: Remotely extract HD 1080P keyframes in seconds via FFmpeg HTTP Range / HLS segment seeking "
            "(without downloading the full video), deduplicate slides via perceptual dHash, auto-crop black borders, "
            "and optionally extract slide/chalkboard text via offline OCR (enabled by default so text-only models like DeepSeek can read every slide)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe_json": {"type": "string", "description": "Path to probe.json created by noteeasy_probe_video."},
                "out_dir": {"type": "string", "description": "Directory to save frames/ and frames_manifest.json."},
                "timestamps": {
                    "type": "string",
                    "description": "Comma-separated target timestamps ('01:20,04:45,09:10'). Omit to use --discover mode.",
                },
                "discover": {
                    "type": "boolean",
                    "description": "Set true when video has no subtitles to automatically detect slide transitions.",
                    "default": False,
                },
                "max_keep": {"type": "integer", "description": "Max distinct keyframes to keep (default 10).", "default": 10},
                "enable_ocr": {
                    "type": "boolean",
                    "description": "Extract text from each keyframe via OCR so text-only LLMs (DeepSeek-V3/R1) can understand slides.",
                    "default": True,
                },
                "vision_provider": {
                    "type": "string",
                    "enum": ["glm", "qwen", "siliconflow", "doubao", "kimi", "openai", "gemini"],
                    "description": "Optional Vision API provider (e.g. 'glm' for free glm-4v-flash) for handwritten math formula OCR.",
                },
            },
            "required": ["probe_json", "out_dir"],
        },
    },
    {
        "name": "noteeasy_render_notes",
        "description": (
            "Step 3 of NoteEasy: Render a concise, non-redundant structured note_payload.json (Knowledge Map + Core Sections "
            "with HD keyframes, LaTeX formulas, code blocks, three-line tables + Self-Test Quiz) into both Word (.docx) and print-grade PDF (.pdf)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "payload_json_path": {"type": "string", "description": "Path to note_payload.json file."},
                "payload_object": {
                    "type": "object",
                    "description": "Alternatively pass the structured note payload JSON object directly (will be saved to out_dir/note_payload.json).",
                },
                "out_dir": {"type": "string", "description": "Optional output directory (defaults to configured NOTEEASY_OUTPUT_DIR / noteeasy.local.json)."},
                "basename": {"type": "string", "description": "Optional output filename stem without extension."},
                "no_quiz": {"type": "boolean", "description": "Omit end-of-note self-test quiz if true.", "default": False},
                "with_markdown": {
                    "type": "boolean",
                    "description": "Also export Obsidian/Notion Markdown (.md) alongside .docx and .pdf.",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "noteeasy_validate_notes",
        "description": (
            "Zero-token deterministic quality checker: validates LaTeX syntax, verifies frame file existence "
            "(blocks accidental contact_sheet embedding), checks frame-section timestamp alignment, and warns on large uncovered lecture gaps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "payload_json_path": {"type": "string", "description": "Path to note_payload.json to validate."}
            },
            "required": ["payload_json_path"],
        },
    },
]


def _run_script(script_name: str, cli_args: list[str], timeout_sec: int = 180) -> dict:
    cmd = [sys.executable, str(SCRIPTS_DIR / script_name), *cli_args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )
    out_text = (proc.stdout or "").strip()
    err_text = (proc.stderr or "").strip()
    try:
        parsed = json.loads(out_text)
    except Exception:
        parsed = {"raw_stdout": out_text}
    if proc.returncode != 0:
        parsed["exit_code"] = proc.returncode
        if err_text:
            parsed["stderr"] = err_text
    return parsed


def dispatch_tool_call(name: str, arguments: dict) -> tuple[bool, str]:
    try:
        if name == "noteeasy_prepare_video":
            flags = ["--url", arguments["url"]]
            if arguments.get("page") is not None:
                flags.extend(["--page", str(arguments["page"])])
            if arguments.get("time_range"):
                flags.extend(["--range", str(arguments["time_range"])])
            if arguments.get("stream_url"):
                flags.extend(["--stream-url", arguments["stream_url"]])
            if arguments.get("max_keep"):
                flags.extend(["--max-keep", str(arguments["max_keep"])])
            if arguments.get("enable_ocr", True):
                flags.append("--ocr")
            if arguments.get("auto_asr"):
                flags.append("--auto-asr")
            if arguments.get("force_refresh"):
                flags.append("--force-refresh")
            res = _run_script("prepare_video.py", flags, timeout_sec=300)
            rec_file = res.get("recommended_transcript_file")
            if rec_file and Path(rec_file).is_file():
                text_preview = Path(rec_file).read_text(encoding="utf-8", errors="replace")
                res["transcript_digest_inline"] = text_preview[:14000]
            return bool(res.get("ok", True)), json.dumps(res, ensure_ascii=False, indent=2)

        if name == "noteeasy_doctor":
            flags = ["--json"]
            if arguments.get("auto_install"):
                flags.append("--install")
            res = _run_script("doctor.py", flags, timeout_sec=120)
            return True, json.dumps(res, ensure_ascii=False, indent=2)

        if name == "noteeasy_list_episodes":
            res = _run_script("probe_video.py", ["--url", arguments["url"], "--list-pages"], timeout_sec=60)
            return True, json.dumps(res, ensure_ascii=False, indent=2)

        if name == "noteeasy_probe_video":
            out_dir = Path(arguments["out_dir"]).resolve()
            flags = ["--url", arguments["url"], "--out-dir", str(out_dir)]
            if arguments.get("stream_url"):
                flags.extend(["--stream-url", arguments["stream_url"]])
            if arguments.get("page") is not None:
                flags.extend(["--page", str(arguments["page"])])
            if arguments.get("time_range"):
                flags.extend(["--range", str(arguments["time_range"])])
            if arguments.get("title"):
                flags.extend(["--title", arguments["title"]])
            if arguments.get("auto_asr"):
                flags.append("--auto-asr")
            res = _run_script("probe_video.py", flags, timeout_sec=240)
            t_path = res.get("transcript_path")
            if t_path and Path(t_path).is_file():
                lines = Path(t_path).read_text(encoding="utf-8", errors="replace").splitlines()
                res["transcript_preview"] = "\n".join(lines[:250])
                res["transcript_total_lines"] = len(lines)
                res["has_more_transcript"] = len(lines) > 250
            return True, json.dumps(res, ensure_ascii=False, indent=2)

        if name == "noteeasy_read_transcript":
            t_file = Path(arguments["transcript_path"]).resolve()
            if not t_file.is_file():
                return False, f"Transcript file not found: {t_file}"
            all_lines = t_file.read_text(encoding="utf-8", errors="replace").splitlines()
            start_idx = max(0, int(arguments.get("start_line", 1)) - 1)
            count = max(1, min(1000, int(arguments.get("max_lines", 250))))
            end_idx = min(len(all_lines), start_idx + count)
            page_payload = {
                "total_lines": len(all_lines),
                "start_line": start_idx + 1,
                "end_line": end_idx,
                "has_more": end_idx < len(all_lines),
                "next_start_line": (end_idx + 1) if end_idx < len(all_lines) else None,
                "content": "\n".join(all_lines[start_idx:end_idx]),
            }
            return True, json.dumps(page_payload, ensure_ascii=False, indent=2)

        if name == "noteeasy_extract_frames":
            flags = [
                "--probe-json",
                str(Path(arguments["probe_json"]).resolve()),
                "--out-dir",
                str(Path(arguments["out_dir"]).resolve()),
            ]
            if arguments.get("timestamps"):
                flags.extend(["--timestamps", str(arguments["timestamps"])])
            elif arguments.get("discover"):
                flags.append("--discover")
            if arguments.get("max_keep"):
                flags.extend(["--max-keep", str(arguments["max_keep"])])
            if arguments.get("enable_ocr", True):
                flags.append("--ocr")
            if arguments.get("vision_provider"):
                flags.extend(["--vision-provider", str(arguments["vision_provider"])])
            res = _run_script("extract_frames.py", flags, timeout_sec=240)
            return True, json.dumps(res, ensure_ascii=False, indent=2)

        if name == "noteeasy_render_notes":
            sys.path.insert(0, str(SCRIPTS_DIR))
            from common import get_default_output_dir

            out_dir = Path(arguments["out_dir"]).resolve() if arguments.get("out_dir") else get_default_output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            payload_path = arguments.get("payload_json_path")
            if not payload_path and arguments.get("payload_object"):
                auto_json = out_dir / "note_payload.json"
                auto_json.write_text(
                    json.dumps(arguments["payload_object"], ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                payload_path = str(auto_json)
            if not payload_path:
                return False, "Must provide either payload_json_path or payload_object"
            flags = ["--input", str(Path(payload_path).resolve()), "--out-dir", str(out_dir)]
            if arguments.get("basename"):
                flags.extend(["--basename", str(arguments["basename"])])
            if arguments.get("no_quiz"):
                flags.append("--no-quiz")
            if arguments.get("with_markdown"):
                flags.append("--with-md")
            res = _run_script("render_notes.py", flags, timeout_sec=120)
            return bool(res.get("ok", True)), json.dumps(res, ensure_ascii=False, indent=2)

        if name == "noteeasy_validate_notes":
            res = _run_script("validate_notes.py", ["--input", str(Path(arguments["payload_json_path"]).resolve())], timeout_sec=30)
            return bool(res.get("ok", False)), json.dumps(res, ensure_ascii=False, indent=2)

        return False, f"Unknown tool: {name}"
    except Exception as exc:
        return False, f"Tool execution failed: {exc}"


def handle_rpc_message(msg: dict) -> dict | None:
    method = msg.get("method")
    msg_id = msg.get("id")

    # Notifications have no id and expect no response
    if msg_id is None:
        return None

    if method == "initialize":
        client_proto = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": client_proto,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS_SCHEMA}}

    if method == "tools/call":
        params = msg.get("params") or {}
        tool_name = params.get("name") or ""
        arguments = params.get("arguments") or {}
        ok, text = dispatch_tool_call(tool_name, arguments)
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": not ok,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    """Auto-detecting stdio loop supporting both MCP JSONL (newline-delimited) and Content-Length framing."""
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    while True:
        first_line = stdin_buf.readline()
        if not first_line:
            break
        stripped = first_line.strip()
        if not stripped:
            continue

        use_content_length = False
        if stripped.lower().startswith(b"content-length:"):
            use_content_length = True
            length = int(stripped.split(b":", 1)[1].strip())
            # Consume remaining headers until blank line
            while True:
                hdr_line = stdin_buf.readline()
                if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                    break
            raw_body = stdin_buf.read(length)
        else:
            raw_body = stripped

        try:
            msg = json.loads(raw_body.decode("utf-8", errors="replace"))
        except Exception:
            continue

        response = handle_rpc_message(msg)
        if response is not None:
            encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
            if use_content_length:
                header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
                stdout_buf.write(header + encoded)
            else:
                stdout_buf.write(encoded + b"\n")
            stdout_buf.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
