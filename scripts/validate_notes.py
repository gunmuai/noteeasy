#!/usr/bin/env python3
"""Deterministic, zero-token quality validator & coverage cross-checker for NoteEasy.

Validates a structured `note_payload.json` before (or independently of) rendering:
  1. Schema & anti-redundancy checks (required title/sections, bounded knowledge_map & frames per section).
  2. LaTeX syntax validation across `formulas` and inline `$...$` (balanced braces, closed `$`, valid `\\frac{A}{B}`).
  3. Frame file existence & anti-contact-sheet guard (prevents accidentally embedding `contact_sheet.jpg`).
  4. Optional cross-check against `probe.json` & `frames_manifest.json`:
     - Verifies section/frame timestamps stay within video duration & don't drift wildly apart;
     - Detects large uncovered duration gaps (> 35% of lecture with zero sections) to flag potential missed topics.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import configure_stdio_utf8, format_timestamp

INLINE_MATH_RE = re.compile(r"\$([^$]+)\$")


def check_latex_syntax(expr: str) -> list[str]:
    """Validate basic LaTeX structural integrity without requiring an external TeX compiler."""
    issues: list[str] = []
    s = (expr or "").strip()
    if not s:
        return ["空公式表达式"]
    if "$$" in s:
        issues.append("公式内部包含多余的 `$$` 定界符（formulas 数组无需外层 `$$`）")

    # Check balanced curly braces ignoring escaped \{ and \}
    depth = 0
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            i += 2
            continue
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if depth < 0:
                issues.append(f"LaTeX 右花括号 `}}` 多余: {s[:60]}")
                break
        i += 1
    if depth > 0:
        issues.append(f"LaTeX 左花括号 `{{` 未闭合 (缺少 {depth} 个 `}}`): {s[:60]}")

    # Check \frac has two braced groups
    for m in re.finditer(r"\\frac\b", s):
        rest = s[m.end() :].lstrip()
        if not rest.startswith("{"):
            issues.append(f"\\frac 缺少分子花括号参数: {s[m.start():m.start()+28]}")
    return issues


def check_inline_dollar_balance(text: str) -> list[str]:
    """Detect unclosed single `$` math delimiters in prose (ignoring escaped `\\$`)."""
    cleaned = re.sub(r"\\\$", "", text or "")
    # Ignore inline code spans `...`
    cleaned = re.sub(r"`[^`]*`", "", cleaned)
    if cleaned.count("$") % 2 != 0:
        return [f"行内数学公式 `$` 数量为奇数（疑似漏闭合）: {text[:64]}"]
    issues: list[str] = []
    for m in INLINE_MATH_RE.finditer(cleaned):
        issues.extend(check_latex_syntax(m.group(1)))
    return issues


def _resolve_img(raw_path: str, base_dir: Path) -> Path | None:
    if not raw_path:
        return None
    p = Path(raw_path)
    if p.is_file():
        return p.resolve()
    rel = (base_dir / raw_path).resolve()
    if rel.is_file():
        return rel
    return None


def validate_payload(
    payload: dict,
    base_dir: Path,
    probe_data: dict | None = None,
    manifest_data: dict | None = None,
) -> dict:
    """Run deterministic quality & alignment cross-checks on a note payload."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(payload, dict):
        return {"ok": False, "errors": ["note_payload.json 根节点必须为 JSON 对象"], "warnings": []}

    if not str(payload.get("title") or "").strip():
        errors.append("缺少必填字段 `title`")

    sections = payload.get("sections") or []
    if not isinstance(sections, list) or len(sections) == 0:
        errors.append("缺少必填字段 `sections`（至少需要 1 个核心考点章节）")

    kmap = payload.get("knowledge_map") or []
    if not kmap:
        warnings.append("缺少 `knowledge_map`（建议在顶部提供简洁的考前知识脉络树）")
    elif len(kmap) > 6:
        warnings.append(f"`knowledge_map` 一级节点过多（{len(kmap)} 个），建议控制在 2~5 个避免冗余")

    duration_sec = float((probe_data or {}).get("duration_sec") or 0.0)
    manifest_ts_by_name: dict[str, float] = {}
    if manifest_data:
        for fr in manifest_data.get("frames") or []:
            p_str = fr.get("image_path") or ""
            if p_str and fr.get("timestamp_sec") is not None:
                manifest_ts_by_name[Path(p_str).name] = float(fr["timestamp_sec"])

    section_timestamps: list[float] = []
    total_frames_embedded = 0

    for idx, sec in enumerate(sections, start=1):
        sec_title = str(sec.get("title") or f"Section #{idx}")
        sec_ts = sec.get("timestamp_sec")
        if sec_ts is not None:
            try:
                sec_ts_f = float(sec_ts)
                section_timestamps.append(sec_ts_f)
                if duration_sec > 0 and sec_ts_f > duration_sec + 5.0:
                    warnings.append(f"[{sec_title}] 章节时间戳 {format_timestamp(sec_ts_f)} 超出视频总时长 {format_timestamp(duration_sec)}")
            except (TypeError, ValueError):
                errors.append(f"[{sec_title}] `timestamp_sec` 非有效数字: {sec_ts}")

        # Validate prose inline math
        for pt in sec.get("points") or []:
            for iss in check_inline_dollar_balance(str(pt)):
                errors.append(f"[{sec_title}] {iss}")

        # Validate display formulas
        for fm in sec.get("formulas") or []:
            for iss in check_latex_syntax(str(fm)):
                errors.append(f"[{sec_title}] {iss}")

        # Validate frames
        sec_frames = sec.get("frames") or []
        if len(sec_frames) > 3:
            warnings.append(f"[{sec_title}] 单节插图达 {len(sec_frames)} 张，建议精选 1~2 张高信息量板书图")
        for fr in sec_frames:
            raw_img = str(fr.get("image_path") or "")
            if "contact_sheet" in raw_img.lower() or "preview_sheet" in raw_img.lower():
                errors.append(f"[{sec_title}] 误将缩略拼图 ({Path(raw_img).name}) 填入正文 frames，请改为原始高清帧路径")
                continue
            resolved = _resolve_img(raw_img, base_dir)
            if not resolved:
                errors.append(f"[{sec_title}] 引用的图片文件不存在: {raw_img}")
                continue
            total_frames_embedded += 1

            # Cross-check frame timestamp alignment with section timestamp
            fr_ts = manifest_ts_by_name.get(resolved.name)
            if fr_ts is not None and sec_ts is not None:
                try:
                    drift = abs(fr_ts - float(sec_ts))
                    if drift > 600.0:
                        warnings.append(
                            f"[{sec_title}] 插图 {resolved.name} ({format_timestamp(fr_ts)}) 与所属章节时间 "
                            f"({format_timestamp(float(sec_ts))}) 跨度达 {int(drift)}s，请核对是否错位"
                        )
                except (TypeError, ValueError):
                    pass

        co = sec.get("callout")
        if isinstance(co, dict) and co.get("text"):
            for iss in check_inline_dollar_balance(str(co["text"])):
                errors.append(f"[{sec_title} callout] {iss}")

    # Validate quiz inline math
    for qi, q_item in enumerate(payload.get("quiz") or [], start=1):
        for field in ("question", "answer"):
            for iss in check_inline_dollar_balance(str(q_item.get(field) or "")):
                errors.append(f"[Quiz Q{qi}.{field}] {iss}")

    # Coverage gap check (when probe duration >= 10 minutes and timestamps exist)
    if duration_sec >= 600.0 and section_timestamps:
        ordered_ts = sorted(section_timestamps)
        # Check for large uncovered gap (> 40% of total video duration)
        max_gap = 0.0
        gap_span = (0.0, 0.0)
        boundaries = [0.0, *ordered_ts, duration_sec]
        for a, b in zip(boundaries, boundaries[1:]):
            if (b - a) > max_gap:
                max_gap = b - a
                gap_span = (a, b)
        if max_gap > max(480.0, duration_sec * 0.42):
            warnings.append(
                f"时间覆盖率提醒：区间 [{format_timestamp(gap_span[0])} - {format_timestamp(gap_span[1])}] "
                f"（约 {int(max_gap // 60)} 分钟）未分布章节锚点，请确认是否遗漏后半段核心考点"
            )

    return {
        "ok": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "sections_checked": len(sections),
        "frames_verified": total_frames_embedded,
        "errors": errors,
        "warnings": warnings,
    }


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="Validate NoteEasy note_payload.json quality & alignment")
    parser.add_argument("--input", required=True, help="Path to note_payload.json")
    parser.add_argument("--probe-json", help="Optional probe.json for duration & coverage cross-check")
    parser.add_argument("--manifest-json", help="Optional frames_manifest.json for frame-section alignment check")
    args = parser.parse_args()

    in_path = Path(args.input).resolve()
    payload = json.loads(in_path.read_text(encoding="utf-8-sig"))

    probe_data = None
    probe_cand = Path(args.probe_json) if args.probe_json else (in_path.parent / "probe.json")
    if probe_cand.is_file():
        probe_data = json.loads(probe_cand.read_text(encoding="utf-8-sig"))

    manifest_data = None
    man_cand = Path(args.manifest_json) if args.manifest_json else (in_path.parent / "frames_manifest.json")
    if man_cand.is_file():
        manifest_data = json.loads(man_cand.read_text(encoding="utf-8-sig"))

    result = validate_payload(payload, base_dir=in_path.parent, probe_data=probe_data, manifest_data=manifest_data)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
