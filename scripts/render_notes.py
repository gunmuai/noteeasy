#!/usr/bin/env python3
"""Dual-channel academic note renderer (.docx + .pdf) for NoteEasy.

Design Principles:
  - Strict Anti-Redundancy: Top metadata ribbon -> concise Knowledge Map tree -> Core Sections
    (with clickable timestamp links, structured formulas/code/tables, auto-scaled HD frames,
    and restrained callouts) -> optional compact Self-Test Quiz.
  - Native Editable Word (.docx): Built with python-docx + custom OpenXML styling (East Asian +
    Latin dual fonts, shaded cards, left-border callouts, three-line academic tables, clickable hyperlinks,
    keep_with_next orphan prevention, and native page number footer).
  - Print-Grade Vector PDF (.pdf): Primary channel uses standalone HTML5/CSS3 (offline LaTeX math
    typesetter + Base64 embedded HD frames) rendered via local Chromium/Edge/Chrome Headless,
    with automatic fallback to Windows Word/WPS COM or cross-platform PyMuPDF Story.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import docx
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    LOCAL_CONFIG_WARNINGS,
    build_jump_url,
    configure_stdio_utf8,
    find_chromium_browser,
    format_timestamp,
    get_default_output_dir,
    get_logger,
    safe_slug,
)
from validate_notes import validate_payload

_LOG = get_logger("noteeasy.render")

# ---------------------------------------------------------------------------
# Offline LaTeX Math -> Unicode (for Word) & -> Styled Math HTML (for PDF)
# ---------------------------------------------------------------------------

LATEX_SYMBOLS = {
    r"\alpha": "α",
    r"\beta": "β",
    r"\gamma": "γ",
    r"\delta": "δ",
    r"\epsilon": "ε",
    r"\varepsilon": "ε",
    r"\zeta": "ζ",
    r"\eta": "η",
    r"\theta": "θ",
    r"\lambda": "λ",
    r"\mu": "μ",
    r"\nu": "ν",
    r"\xi": "ξ",
    r"\pi": "π",
    r"\rho": "ρ",
    r"\sigma": "σ",
    r"\tau": "τ",
    r"\phi": "φ",
    r"\varphi": "φ",
    r"\chi": "χ",
    r"\psi": "ψ",
    r"\omega": "ω",
    r"\Gamma": "Γ",
    r"\Delta": "Δ",
    r"\Theta": "Θ",
    r"\Lambda": "Λ",
    r"\Sigma": "Σ",
    r"\Phi": "Φ",
    r"\Psi": "Ψ",
    r"\Omega": "Ω",
    r"\infty": "∞",
    r"\partial": "∂",
    r"\nabla": "∇",
    r"\sum": "∑",
    r"\prod": "∏",
    r"\int": "∫",
    r"\oint": "∮",
    r"\to": "→",
    r"\rightarrow": "→",
    r"\leftarrow": "←",
    r"\Rightarrow": "⇒",
    r"\Leftarrow": "⇐",
    r"\Leftrightarrow": "⇔",
    r"\iff": "⇔",
    r"\implies": "⇒",
    r"\approx": "≈",
    r"\equiv": "≡",
    r"\neq": "≠",
    r"\ne": "≠",
    r"\leq": "≤",
    r"\le": "≤",
    r"\geq": "≥",
    r"\ge": "≥",
    r"\ll": "≪",
    r"\gg": "≫",
    r"\pm": "±",
    r"\mp": "∓",
    r"\times": "×",
    r"\cdot": "·",
    r"\div": "÷",
    r"\in": "∈",
    r"\notin": "∉",
    r"\subset": "⊂",
    r"\subseteq": "⊆",
    r"\supset": "⊃",
    r"\supseteq": "⊇",
    r"\cup": "∪",
    r"\cap": "∩",
    r"\circ": "∘",
    r"\mid": "|",
    r"\forall": "∀",
    r"\exists": "∃",
    r"\emptyset": "∅",
    r"\therefore": "∴",
    r"\because": "∵",
    r"\dots": "…",
    r"\cdots": "⋯",
    r"\ldots": "…",
    r"\sim": "∼",
    r"\propto": "∝",
    r"\perp": "⊥",
    r"\parallel": "∥",
    r"\mathbb{R}": "ℝ",
    r"\mathbb{Z}": "ℤ",
    r"\mathbb{N}": "ℕ",
    r"\mathbb{Q}": "ℚ",
    r"\mathbb{C}": "ℂ",
}

LATEX_FUNCTIONS = (
    "lim",
    "sin",
    "cos",
    "tan",
    "cot",
    "sec",
    "csc",
    "arcsin",
    "arccos",
    "arctan",
    "ln",
    "log",
    "exp",
    "max",
    "min",
    "sup",
    "inf",
    "det",
    "rank",
    "dim",
)


def _extract_braced(s: str, pos: int) -> tuple[str, int] | None:
    """Extract balanced {...} content starting at pos (where s[pos] == '{')."""
    if pos >= len(s) or s[pos] != "{":
        return None
    depth = 0
    start = pos + 1
    i = pos
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    return None


def latex_to_readable_unicode(expr: str) -> str:
    """Convert common LaTeX math into clean readable mathematical text for Word paragraphs."""
    s = expr.strip().strip("$")
    s = s.replace(r"\left", "").replace(r"\right", "")
    s = re.sub(r"\\text\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\mathrm\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\mathbf\{([^{}]*)\}", r"\1", s)

    # Iteratively flatten \frac{A}{B} -> (A)/(B) or A/B
    for _ in range(6):
        idx = s.find(r"\frac")
        if idx == -1:
            break
        num_res = _extract_braced(s, idx + 5)
        if not num_res:
            break
        num_str, next_pos = num_res
        den_res = _extract_braced(s, next_pos)
        if not den_res:
            break
        den_str, end_pos = den_res
        n_fmt = f"({num_str})" if ("+" in num_str or "-" in num_str) and len(num_str) > 2 else num_str
        d_fmt = f"({den_str})" if ("+" in den_str or "-" in den_str or " " in den_str) and len(den_str) > 2 else den_str
        s = f"{s[:idx]}{n_fmt}/{d_fmt}{s[end_pos:]}"

    # \sqrt{A} -> √(A)
    for _ in range(4):
        idx = s.find(r"\sqrt")
        if idx == -1:
            break
        rad_res = _extract_braced(s, idx + 5)
        if not rad_res:
            break
        rad_str, end_pos = rad_res
        s = f"{s[:idx]}√({rad_str}){s[end_pos:]}"

    for fn in LATEX_FUNCTIONS:
        s = re.sub(rf"\\{fn}\b", fn, s)
    for k, v in sorted(LATEX_SYMBOLS.items(), key=lambda kv: len(kv[0]), reverse=True):
        s = s.replace(k, v)

    s = re.sub(r"\^\{([^{}]+)\}", lambda m: f"^({m.group(1)})" if len(m.group(1)) > 1 else f"^{m.group(1)}", s)
    s = re.sub(r"_\{([^{}]+)\}", lambda m: f"_({m.group(1)})" if len(m.group(1)) > 1 else f"_{m.group(1)}", s)
    s = s.replace(r"\{", "{").replace(r"\}", "}").replace(r"\,", " ").replace(r"\;", " ").replace(r"\quad", "  ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def latex_to_math_html(expr: str) -> str:
    """Render LaTeX math offline into publication-style HTML with stacked fractions, radicals, sup/sub."""
    s = expr.strip().strip("$")
    s = s.replace(r"\left(", "(").replace(r"\right)", ")")
    s = s.replace(r"\left[", "[").replace(r"\right]", "]")
    s = s.replace(r"\left|", "|").replace(r"\right|", "|")
    s = s.replace(r"\left", "").replace(r"\right", "")
    for bb_cmd, bb_sym in ((r"\mathbb{R}", "ℝ"), (r"\mathbb{Z}", "ℤ"), (r"\mathbb{N}", "ℕ"), (r"\mathbb{Q}", "ℚ"), (r"\mathbb{C}", "ℂ")):
        s = s.replace(bb_cmd, bb_sym)

    def _convert_segment(seg: str) -> str:
        out: list[str] = []
        i = 0
        n = len(seg)
        while i < n:
            if seg.startswith(r"\frac", i):
                num_res = _extract_braced(seg, i + 5)
                if num_res:
                    den_res = _extract_braced(seg, num_res[1])
                    if den_res:
                        num_html = _convert_segment(num_res[0])
                        den_html = _convert_segment(den_res[0])
                        out.append(
                            f'<span class="mfrac"><span class="mnum">{num_html}</span>'
                            f'<span class="mden">{den_html}</span></span>'
                        )
                        i = den_res[1]
                        continue
            if seg.startswith(r"\sqrt", i):
                rad_res = _extract_braced(seg, i + 5)
                if rad_res:
                    out.append(f'<span class="msqrt">&radic;<span class="mrad">{_convert_segment(rad_res[0])}</span></span>')
                    i = rad_res[1]
                    continue
            for cmd in (r"\text", r"\mathrm", r"\mathbf"):
                if seg.startswith(cmd, i):
                    br = _extract_braced(seg, i + len(cmd))
                    if br:
                        cls = "mbf" if cmd == r"\mathbf" else "mrm"
                        out.append(f'<span class="{cls}">{html.escape(br[0])}</span>')
                        i = br[1]
                        break
            else:
                if seg[i] in ("^", "_"):
                    tag = "sup" if seg[i] == "^" else "sub"
                    if i + 1 < n and seg[i + 1] == "{":
                        br = _extract_braced(seg, i + 1)
                        if br:
                            out.append(f"<{tag}>{_convert_segment(br[0])}</{tag}>")
                            i = br[1]
                            continue
                    elif i + 1 < n:
                        out.append(f"<{tag}>{html.escape(seg[i + 1])}</{tag}>")
                        i += 2
                        continue

                if seg[i] == "\\":
                    m_cmd = re.match(r"\\[A-Za-z]+", seg[i:])
                    if m_cmd:
                        token = m_cmd.group(0)
                        fn_name = token[1:]
                        if fn_name in LATEX_FUNCTIONS:
                            out.append(f'<span class="mfn">{fn_name}</span>')
                        elif token in LATEX_SYMBOLS:
                            out.append(html.escape(LATEX_SYMBOLS[token]))
                        elif token in (r"\,", r"\;", r"\quad", r"\qquad"):
                            out.append("&nbsp;")
                        else:
                            out.append(html.escape(fn_name))
                        i += len(token)
                        continue
                    if i + 1 < n:
                        out.append(html.escape(seg[i + 1]))
                        i += 2
                        continue

                out.append(html.escape(seg[i]))
                i += 1
        return "".join(out)

    return f'<span class="math-expr">{_convert_segment(s)}</span>'


# ---------------------------------------------------------------------------
# Inline Markdown (`**bold**`, `` `code` ``, `$math$`) Parsers
# ---------------------------------------------------------------------------

INLINE_TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\$[^$]+\$)")
INNER_CODE_MATH_RE = re.compile(r"(`[^`]+`|\$[^$]+\$)")


def parse_inline_tokens(text: str) -> list[tuple[str, str]]:
    """Tokenize string into [('text'|'bold'|'bold_code'|'bold_math'|'code'|'math', content), ...]."""
    tokens: list[tuple[str, str]] = []
    pos = 0
    for m in INLINE_TOKEN_RE.finditer(text or ""):
        if m.start() > pos:
            tokens.append(("text", text[pos : m.start()]))
        raw = m.group(0)
        if raw.startswith("**") and raw.endswith("**"):
            inner = raw[2:-2]
            ipos = 0
            for im in INNER_CODE_MATH_RE.finditer(inner):
                if im.start() > ipos:
                    tokens.append(("bold", inner[ipos : im.start()]))
                iraw = im.group(0)
                if iraw.startswith("`"):
                    tokens.append(("code", iraw[1:-1]))
                else:
                    tokens.append(("math", iraw[1:-1]))
                ipos = im.end()
            if ipos < len(inner):
                tokens.append(("bold", inner[ipos:]))
        elif raw.startswith("`") and raw.endswith("`"):
            tokens.append(("code", raw[1:-1]))
        elif raw.startswith("$") and raw.endswith("$"):
            tokens.append(("math", raw[1:-1]))
        pos = m.end()
    if pos < len(text or ""):
        tokens.append(("text", text[pos:]))
    return tokens


def render_inline_html(text: str) -> str:
    parts: list[str] = []
    for kind, val in parse_inline_tokens(text):
        if kind == "bold":
            parts.append(f"<strong>{html.escape(val)}</strong>")
        elif kind == "code":
            parts.append(f"<code>{html.escape(val)}</code>")
        elif kind == "math":
            parts.append(latex_to_math_html(val))
        else:
            parts.append(html.escape(val))
    return "".join(parts)


# ---------------------------------------------------------------------------
# Word (.docx) Native Builder
# ---------------------------------------------------------------------------

COLOR_INK = RGBColor(0x0F, 0x17, 0x2A)       # #0F172A Deep slate
COLOR_BODY = RGBColor(0x1E, 0x29, 0x3B)      # #1E293B Charcoal body
COLOR_MUTED = RGBColor(0x64, 0x74, 0x8B)     # #64748B Muted gray
COLOR_ACCENT = RGBColor(0x25, 0x63, 0xEB)    # #2563EB Academic royal blue
COLOR_CODE = RGBColor(0x0F, 0x17, 0x2A)


def set_run_fonts(
    run: docx.text.run.Run,
    latin: str = "Segoe UI",
    east_asia: str = "Microsoft YaHei",
    size_pt: float = 10.5,
    color: RGBColor = COLOR_BODY,
    bold: bool = False,
    italic: bool = False,
) -> None:
    run.bold = bold
    run.italic = italic
    run.font.name = latin
    run.font.size = Pt(size_pt)
    run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), latin)
    rFonts.set(qn("w:hAnsi"), latin)
    rFonts.set(qn("w:cs"), latin)
    rFonts.set(qn("w:eastAsia"), east_asia)


def add_hyperlink(
    paragraph: docx.text.paragraph.Paragraph,
    url: str,
    label: str,
    size_pt: float = 9.5,
    color_hex: str = "2563EB",
) -> None:
    """Insert a native clickable OpenXML hyperlink into a Word paragraph."""
    if not url or not url.startswith(("http://", "https://")):
        r = paragraph.add_run(label)
        set_run_fonts(r, size_pt=size_pt, color=COLOR_ACCENT)
        return

    part = paragraph.part
    r_id = part.relate_to(
        url, docx.opc.constants.RELATIONSHIP_TYPE.HYPERLINK, is_external=True
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)

    new_run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), "Segoe UI")
    rFonts.set(qn("w:hAnsi"), "Segoe UI")
    rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    rPr.append(rFonts)

    c = OxmlElement("w:color")
    c.set(qn("w:val"), color_hex)
    rPr.append(c)

    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    rPr.append(u)

    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(size_pt * 2)))
    rPr.append(sz)

    new_run.append(rPr)
    t = OxmlElement("w:t")
    t.text = label
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


MATH_SUB_SUP_RE = re.compile(r"([_^])(?:\(([^()]+)\)|([A-Za-z0-9+\-]))")


def append_math_runs_docx(
    paragraph: docx.text.paragraph.Paragraph,
    latex_expr: str,
    size_pt: float = 10.5,
    color: RGBColor = COLOR_INK,
) -> None:
    """Render readable math in Word with genuine native OpenXML subscript/superscript runs."""
    readable = latex_to_readable_unicode(latex_expr)
    pos = 0
    for m in MATH_SUB_SUP_RE.finditer(readable):
        if m.start() > pos:
            r_base = paragraph.add_run(readable[pos : m.start()])
            set_run_fonts(r_base, latin="Cambria Math", size_pt=size_pt, color=color, italic=True)
        op = m.group(1)
        script_txt = m.group(2) if m.group(2) is not None else m.group(3)
        r_sc = paragraph.add_run(script_txt)
        set_run_fonts(r_sc, latin="Cambria Math", size_pt=size_pt, color=color, italic=False)
        if op == "^":
            r_sc.font.superscript = True
        else:
            r_sc.font.subscript = True
        pos = m.end()
    if pos < len(readable):
        r_tail = paragraph.add_run(readable[pos:])
        set_run_fonts(r_tail, latin="Cambria Math", size_pt=size_pt, color=color, italic=True)


def append_rich_runs(
    paragraph: docx.text.paragraph.Paragraph,
    text: str,
    size_pt: float = 10.5,
    base_color: RGBColor = COLOR_BODY,
) -> None:
    for kind, val in parse_inline_tokens(text):
        if kind == "math":
            append_math_runs_docx(paragraph, val, size_pt=size_pt, color=COLOR_INK)
            continue
        r = paragraph.add_run()
        if kind == "bold":
            r.text = val
            set_run_fonts(r, size_pt=size_pt, color=COLOR_INK, bold=True)
        elif kind == "code":
            r.text = val
            set_run_fonts(r, latin="Consolas", size_pt=size_pt - 0.5, color=RGBColor(0xB9, 0x1C, 0x1C))
            shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="F1F5F9" w:val="clear"/>')
            r._r.get_or_add_rPr().append(shd)
        else:
            r.text = val
            set_run_fonts(r, size_pt=size_pt, color=base_color)


def set_cell_shading_and_borders(
    cell,
    fill_hex: str,
    left_border_hex: str | None = None,
    left_size: int = 24,
    all_border_hex: str | None = None,
    pad_top: int = 130,
    pad_bottom: int = 130,
    pad_left: int = 200,
    pad_right: int = 180,
) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
    tcPr.append(shd)

    top_b = f'<w:top w:val="single" w:sz="4" w:space="0" w:color="{all_border_hex}"/>' if all_border_hex else '<w:top w:val="none"/>'
    bot_b = f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{all_border_hex}"/>' if all_border_hex else '<w:bottom w:val="none"/>'
    right_b = f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{all_border_hex}"/>' if all_border_hex else '<w:right w:val="none"/>'
    if left_border_hex:
        left_b = f'<w:left w:val="single" w:sz="{left_size}" w:space="0" w:color="{left_border_hex}"/>'
    elif all_border_hex:
        left_b = f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{all_border_hex}"/>'
    else:
        left_b = '<w:left w:val="none"/>'

    borders = parse_xml(f'<w:tcBorders {nsdecls("w")}>{top_b}{left_b}{bot_b}{right_b}</w:tcBorders>')
    tcPr.append(borders)

    mar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'<w:top w:w="{pad_top}" w:type="dxa"/>'
        f'<w:left w:w="{pad_left}" w:type="dxa"/>'
        f'<w:bottom w:w="{pad_bottom}" w:type="dxa"/>'
        f'<w:right w:w="{pad_right}" w:type="dxa"/>'
        f"</w:tcMar>"
    )
    tcPr.append(mar)


def add_paragraph_bottom_border(paragraph, color_hex: str = "CBD5E1", size_eighths: int = 8) -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'<w:bottom w:val="single" w:sz="{size_eighths}" w:space="6" w:color="{color_hex}"/>'
        f"</w:pBdr>"
    )
    pPr.append(pBdr)


def add_page_number_footer(section, course_title: str) -> None:
    footer = section.footer
    p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_prefix = p.add_run(f"NoteEasy 精编笔记 · {course_title[:28]}   |   第 ")
    set_run_fonts(r_prefix, size_pt=8.5, color=COLOR_MUTED)

    fld = parse_xml(r'<w:fldSimple %s w:instr="PAGE"/>' % nsdecls("w"))
    p._p.append(fld)

    r_suffix = p.add_run(" 页")
    set_run_fonts(r_suffix, size_pt=8.5, color=COLOR_MUTED)


def resolve_image_path(raw_path: str, base_dir: Path) -> Path | None:
    if not raw_path:
        return None
    p = Path(raw_path)
    if p.is_file():
        return p.resolve()
    rel = (base_dir / raw_path).resolve()
    if rel.is_file():
        return rel
    return None


def build_docx(payload: dict, out_docx: Path, base_dir: Path, include_quiz: bool = True) -> None:
    doc = docx.Document()

    # Configure A4 geometry
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(1.9)
    sec.bottom_margin = Cm(1.9)
    sec.left_margin = Cm(2.0)
    sec.right_margin = Cm(2.0)
    content_width_cm = 17.0

    title = payload.get("title") or "未命名课程笔记"
    subtitle = payload.get("subtitle") or ""
    meta = payload.get("meta") or {}
    source_url = meta.get("source_url") or ""
    add_page_number_footer(sec, title)

    # 1. Header Banner
    subject_tag = meta.get("subject_tag") or meta.get("platform") or "NoteEasy 视频精编笔记"
    p_tag = doc.add_paragraph()
    p_tag.paragraph_format.space_before = Pt(0)
    p_tag.paragraph_format.space_after = Pt(2)
    r_tag = p_tag.add_run(str(subject_tag).upper())
    set_run_fonts(r_tag, size_pt=9.0, color=COLOR_ACCENT, bold=True)

    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_before = Pt(0)
    p_title.paragraph_format.space_after = Pt(4 if subtitle else 6)
    p_title.paragraph_format.keep_with_next = True
    r_title = p_title.add_run(title)
    set_run_fonts(r_title, size_pt=19.0, color=COLOR_INK, bold=True)

    if subtitle:
        p_sub = doc.add_paragraph()
        p_sub.paragraph_format.space_before = Pt(0)
        p_sub.paragraph_format.space_after = Pt(6)
        p_sub.paragraph_format.keep_with_next = True
        r_sub = p_sub.add_run(subtitle)
        set_run_fonts(r_sub, size_pt=11.0, color=COLOR_MUTED)

    p_meta = doc.add_paragraph()
    p_meta.paragraph_format.space_before = Pt(0)
    p_meta.paragraph_format.space_after = Pt(12)
    meta_bits: list[str] = []
    if meta.get("platform"):
        meta_bits.append(f"平台：{meta['platform']}")
    if meta.get("speaker"):
        meta_bits.append(f"主讲：{meta['speaker']}")
    if meta.get("duration"):
        meta_bits.append(f"时长：{meta['duration']}")
    meta_bits.append(f"日期：{meta.get('date') or date.today().isoformat()}")
    r_meta = p_meta.add_run("   |   ".join(meta_bits))
    set_run_fonts(r_meta, size_pt=9.0, color=COLOR_MUTED)
    if source_url:
        r_sep = p_meta.add_run("   |   ")
        set_run_fonts(r_sep, size_pt=9.0, color=COLOR_MUTED)
        add_hyperlink(p_meta, source_url, "原视频链接 ↗", size_pt=9.0)
    add_paragraph_bottom_border(p_meta, color_hex="CBD5E1", size_eighths=8)

    # 2. Concise Pre-Exam Knowledge Map (考前知识脉络)
    kmap = payload.get("knowledge_map") or []
    if kmap:
        tbl = doc.add_table(rows=1, cols=1)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.autofit = False
        cell = tbl.cell(0, 0)
        cell.width = Cm(content_width_cm)
        set_cell_shading_and_borders(
            cell,
            fill_hex="F8FAFC",
            left_border_hex="2563EB",
            left_size=24,
            all_border_hex="E2E8F0",
            pad_top=150,
            pad_bottom=150,
            pad_left=220,
            pad_right=200,
        )

        p_km_hdr = cell.paragraphs[0]
        p_km_hdr.paragraph_format.space_before = Pt(0)
        p_km_hdr.paragraph_format.space_after = Pt(6)
        p_km_hdr.paragraph_format.keep_with_next = True
        r_km = p_km_hdr.add_run("考前知识脉络")
        set_run_fonts(r_km, size_pt=11.5, color=COLOR_ACCENT, bold=True)

        for idx, entry in enumerate(kmap):
            if isinstance(entry, str):
                node_title, children = entry, []
            else:
                node_title = entry.get("node") or entry.get("title") or ""
                children = entry.get("children") or entry.get("items") or []

            p_node = cell.add_paragraph()
            p_node.paragraph_format.space_before = Pt(3 if idx > 0 else 0)
            p_node.paragraph_format.space_after = Pt(2)
            r_arrow = p_node.add_run(f"{idx + 1}. ")
            set_run_fonts(r_arrow, size_pt=10.0, color=COLOR_ACCENT, bold=True)
            append_rich_runs(p_node, f"**{node_title}**", size_pt=10.0, base_color=COLOR_INK)

            for c_idx, child in enumerate(children):
                p_ch = cell.add_paragraph()
                p_ch.paragraph_format.left_indent = Cm(0.55)
                p_ch.paragraph_format.space_before = Pt(0)
                p_ch.paragraph_format.space_after = Pt(1.5)
                branch = "└─ " if c_idx == len(children) - 1 else "├─ "
                r_br = p_ch.add_run(branch)
                set_run_fonts(r_br, latin="Consolas", size_pt=9.5, color=COLOR_MUTED)
                append_rich_runs(p_ch, str(child), size_pt=9.5, base_color=COLOR_BODY)

        p_spacer = doc.add_paragraph()
        p_spacer.paragraph_format.space_before = Pt(0)
        p_spacer.paragraph_format.space_after = Pt(6)

    # 3. Core Knowledge Sections
    fig_counter = 1
    for sec_idx, sec_item in enumerate(payload.get("sections") or []):
        sec_title = sec_item.get("title") or f"考点 {sec_idx + 1}"
        ts_sec = sec_item.get("timestamp_sec")
        ts_label = sec_item.get("timestamp_label") or (
            format_timestamp(float(ts_sec)) if ts_sec is not None else ""
        )
        jump_url = sec_item.get("jump_url") or (
            build_jump_url(source_url, float(ts_sec)) if (source_url and ts_sec is not None) else ""
        )

        p_h2 = doc.add_paragraph()
        p_h2.paragraph_format.space_before = Pt(12 if sec_idx > 0 else 4)
        p_h2.paragraph_format.space_after = Pt(5)
        p_h2.paragraph_format.keep_with_next = True
        r_h2 = p_h2.add_run(sec_title)
        set_run_fonts(r_h2, size_pt=13.5, color=COLOR_INK, bold=True)
        if ts_label:
            r_sp = p_h2.add_run("   ")
            set_run_fonts(r_sp, size_pt=9.5)
            add_hyperlink(p_h2, jump_url, f"[⏱ {ts_label} 原片回看]", size_pt=9.5)
        add_paragraph_bottom_border(p_h2, color_hex="E2E8F0", size_eighths=6)

        # Bullet points
        for pt_text in sec_item.get("points") or []:
            p_pt = doc.add_paragraph()
            p_pt.paragraph_format.left_indent = Cm(0.45)
            p_pt.paragraph_format.first_line_indent = Cm(-0.35)
            p_pt.paragraph_format.space_before = Pt(1.5)
            p_pt.paragraph_format.space_after = Pt(3.5)
            p_pt.paragraph_format.line_spacing = 1.28
            r_bul = p_pt.add_run("•  ")
            set_run_fonts(r_bul, size_pt=10.5, color=COLOR_ACCENT, bold=True)
            append_rich_runs(p_pt, str(pt_text), size_pt=10.5, base_color=COLOR_BODY)

        # Display formulas
        for formula in sec_item.get("formulas") or []:
            f_tbl = doc.add_table(rows=1, cols=1)
            f_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            f_tbl.autofit = False
            f_cell = f_tbl.cell(0, 0)
            f_cell.width = Cm(content_width_cm)
            set_cell_shading_and_borders(
                f_cell,
                fill_hex="F8FAFC",
                all_border_hex="E2E8F0",
                pad_top=90,
                pad_bottom=90,
                pad_left=160,
                pad_right=160,
            )
            fp = f_cell.paragraphs[0]
            fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            fp.paragraph_format.space_before = Pt(0)
            fp.paragraph_format.space_after = Pt(0)
            append_math_runs_docx(fp, str(formula), size_pt=11.0, color=COLOR_INK)

            sp = doc.add_paragraph()
            sp.paragraph_format.space_before = Pt(0)
            sp.paragraph_format.space_after = Pt(3)

        # Code blocks
        for cb in sec_item.get("code_blocks") or []:
            code_text = cb.get("code", "") if isinstance(cb, dict) else str(cb)
            lang = cb.get("language", "") if isinstance(cb, dict) else ""
            if not code_text.strip():
                continue
            c_tbl = doc.add_table(rows=1, cols=1)
            c_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            c_tbl.autofit = False
            c_cell = c_tbl.cell(0, 0)
            c_cell.width = Cm(content_width_cm)
            set_cell_shading_and_borders(
                c_cell,
                fill_hex="F1F5F9",
                all_border_hex="CBD5E1",
                pad_top=100,
                pad_bottom=100,
                pad_left=160,
                pad_right=160,
            )
            cp = c_cell.paragraphs[0]
            cp.paragraph_format.space_before = Pt(0)
            cp.paragraph_format.space_after = Pt(0)
            if lang:
                rl = cp.add_run(f"# {lang}\n")
                set_run_fonts(rl, latin="Consolas", size_pt=8.5, color=COLOR_MUTED, bold=True)
            for l_idx, code_line in enumerate(code_text.rstrip().splitlines()):
                if l_idx > 0:
                    cp = c_cell.add_paragraph()
                    cp.paragraph_format.space_before = Pt(0)
                    cp.paragraph_format.space_after = Pt(0)
                rc = cp.add_run(code_line if code_line else " ")
                set_run_fonts(rc, latin="Consolas", size_pt=9.0, color=COLOR_CODE)

            sp = doc.add_paragraph()
            sp.paragraph_format.space_before = Pt(0)
            sp.paragraph_format.space_after = Pt(3)

        # Academic Three-Line Table (三线表)
        tbl_spec = sec_item.get("table")
        if isinstance(tbl_spec, dict) and tbl_spec.get("headers") and tbl_spec.get("rows"):
            headers = [str(h) for h in tbl_spec["headers"]]
            rows_data = tbl_spec["rows"]
            ncols = len(headers)
            col_w = content_width_cm / max(1, ncols)

            dtbl = doc.add_table(rows=1 + len(rows_data), cols=ncols)
            dtbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            dtbl.autofit = False

            # Header row
            for c_i, h_text in enumerate(headers):
                cell = dtbl.cell(0, c_i)
                cell.width = Cm(col_w)
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                tcPr = cell._tc.get_or_add_tcPr()
                tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:fill="F1F5F9"/>'))
                tcPr.append(
                    parse_xml(
                        f'<w:tcBorders {nsdecls("w")}>'
                        f'<w:top w:val="single" w:sz="12" w:space="0" w:color="0F172A"/>'
                        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="475569"/>'
                        f'<w:left w:val="none"/><w:right w:val="none"/>'
                        f"</w:tcBorders>"
                    )
                )
                hp = cell.paragraphs[0]
                hp.paragraph_format.space_before = Pt(3)
                hp.paragraph_format.space_after = Pt(3)
                append_rich_runs(hp, f"**{h_text}**", size_pt=9.5, base_color=COLOR_INK)

            for r_i, r_vals in enumerate(rows_data):
                is_last = r_i == len(rows_data) - 1
                fill = "FFFFFF" if r_i % 2 == 0 else "F8FAFC"
                bot_xml = (
                    '<w:bottom w:val="single" w:sz="12" w:space="0" w:color="0F172A"/>'
                    if is_last
                    else '<w:bottom w:val="single" w:sz="2" w:space="0" w:color="E2E8F0"/>'
                )
                for c_i in range(ncols):
                    val_str = str(r_vals[c_i]) if c_i < len(r_vals) else ""
                    cell = dtbl.cell(r_i + 1, c_i)
                    cell.width = Cm(col_w)
                    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                    tcPr = cell._tc.get_or_add_tcPr()
                    tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:fill="{fill}"/>'))
                    tcPr.append(
                        parse_xml(
                            f'<w:tcBorders {nsdecls("w")}>'
                            f'<w:top w:val="none"/>{bot_xml}'
                            f'<w:left w:val="none"/><w:right w:val="none"/>'
                            f"</w:tcBorders>"
                        )
                    )
                    rp = cell.paragraphs[0]
                    rp.paragraph_format.space_before = Pt(2.5)
                    rp.paragraph_format.space_after = Pt(2.5)
                    append_rich_runs(rp, val_str, size_pt=9.5, base_color=COLOR_BODY)

            sp = doc.add_paragraph()
            sp.paragraph_format.space_before = Pt(0)
            sp.paragraph_format.space_after = Pt(4)

        # Embedded HD Keyframes
        for fr_item in sec_item.get("frames") or []:
            img_path = resolve_image_path(fr_item.get("image_path", ""), base_dir)
            if not img_path:
                continue
            with Image.open(img_path) as im:
                iw, ih = im.size
            aspect = ih / float(max(1, iw))
            max_w_cm = 14.8
            max_h_cm = 8.6
            disp_w_cm = max_w_cm
            if disp_w_cm * aspect > max_h_cm:
                disp_w_cm = max_h_cm / aspect

            p_img = doc.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.paragraph_format.space_before = Pt(4)
            p_img.paragraph_format.space_after = Pt(2)
            p_img.paragraph_format.keep_with_next = True
            p_img.add_run().add_picture(str(img_path), width=Cm(disp_w_cm))

            cap_text = fr_item.get("caption") or f"图 {fig_counter}：关键帧画面"
            if not cap_text.startswith("图"):
                cap_text = f"图 {fig_counter}：{cap_text}"
            f_ts = fr_item.get("timestamp_label") or ts_label
            f_url = fr_item.get("jump_url") or jump_url

            p_cap = doc.add_paragraph()
            p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_cap.paragraph_format.space_before = Pt(0)
            p_cap.paragraph_format.space_after = Pt(6)
            rc = p_cap.add_run(cap_text)
            set_run_fonts(rc, size_pt=9.0, color=COLOR_MUTED)
            if f_ts:
                rs = p_cap.add_run("  ")
                set_run_fonts(rs, size_pt=9.0)
                add_hyperlink(p_cap, f_url, f"[{f_ts}]", size_pt=9.0)
            fig_counter += 1

        # Restrained Callout Box (only when genuinely warranted)
        callout = sec_item.get("callout")
        if isinstance(callout, dict) and callout.get("text"):
            kind = (callout.get("kind") or "exam_focus").lower()
            if kind == "pitfall":
                bg_hex, border_hex, default_lbl, title_rgb = (
                    "FFFBEB",
                    "D97706",
                    "易错警示",
                    RGBColor(0xB4, 0x53, 0x09),
                )
            elif kind == "tip":
                bg_hex, border_hex, default_lbl, title_rgb = (
                    "ECFDF5",
                    "059669",
                    "解题技巧",
                    RGBColor(0x04, 0x78, 0x57),
                )
            else:
                bg_hex, border_hex, default_lbl, title_rgb = (
                    "EFF6FF",
                    "2563EB",
                    "必考重点",
                    COLOR_ACCENT,
                )

            co_tbl = doc.add_table(rows=1, cols=1)
            co_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            co_tbl.autofit = False
            co_cell = co_tbl.cell(0, 0)
            co_cell.width = Cm(content_width_cm)
            set_cell_shading_and_borders(
                co_cell,
                fill_hex=bg_hex,
                left_border_hex=border_hex,
                left_size=24,
                pad_top=100,
                pad_bottom=100,
                pad_left=180,
                pad_right=160,
            )
            cp = co_cell.paragraphs[0]
            cp.paragraph_format.space_before = Pt(0)
            cp.paragraph_format.space_after = Pt(0)
            r_lbl = cp.add_run(f"▎{callout.get('title') or default_lbl}：")
            set_run_fonts(r_lbl, size_pt=10.0, color=title_rgb, bold=True)
            append_rich_runs(cp, str(callout["text"]), size_pt=10.0, base_color=COLOR_BODY)

            sp = doc.add_paragraph()
            sp.paragraph_format.space_before = Pt(0)
            sp.paragraph_format.space_after = Pt(4)

    # 4. Optional Compact Pre-Exam Self-Test Quiz
    quiz_items = payload.get("quiz") or []
    if include_quiz and quiz_items:
        p_qh = doc.add_paragraph()
        p_qh.paragraph_format.space_before = Pt(12)
        p_qh.paragraph_format.space_after = Pt(6)
        p_qh.paragraph_format.keep_with_next = True
        r_qh = p_qh.add_run("考前快速自测")
        set_run_fonts(r_qh, size_pt=13.0, color=COLOR_INK, bold=True)
        add_paragraph_bottom_border(p_qh, color_hex="CBD5E1", size_eighths=6)

        for q_idx, q_item in enumerate(quiz_items, start=1):
            pq = doc.add_paragraph()
            pq.paragraph_format.space_before = Pt(3)
            pq.paragraph_format.space_after = Pt(1.5)
            pq.paragraph_format.keep_with_next = True
            rq_num = pq.add_run(f"Q{q_idx}. ")
            set_run_fonts(rq_num, size_pt=10.0, color=COLOR_ACCENT, bold=True)
            append_rich_runs(pq, f"**{q_item.get('question', '')}**", size_pt=10.0, base_color=COLOR_INK)

            pa = doc.add_paragraph()
            pa.paragraph_format.left_indent = Cm(0.55)
            pa.paragraph_format.space_before = Pt(0)
            pa.paragraph_format.space_after = Pt(4)
            ra_lbl = pa.add_run("解析：")
            set_run_fonts(ra_lbl, size_pt=9.5, color=COLOR_MUTED, bold=True)
            append_rich_runs(pa, str(q_item.get("answer", "")), size_pt=9.5, base_color=COLOR_MUTED)

    out_docx.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_docx))


# ---------------------------------------------------------------------------
# Print-Grade HTML -> Vector PDF Builder (with Fallbacks)
# ---------------------------------------------------------------------------

PRINT_CSS = """
@page {
  size: A4 portrait;
  margin: 18mm 18mm 18mm 18mm;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 0;
  font-family: "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  font-size: 10.5pt;
  line-height: 1.62;
  color: #1e293b;
  background: #ffffff;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}
a { color: #2563eb; text-decoration: none; }
a:hover { text-decoration: underline; }
.header-banner {
  border-bottom: 1.5px solid #cbd5e1;
  padding-bottom: 10px;
  margin-bottom: 14px;
}
.subject-tag {
  font-size: 8.5pt;
  font-weight: 700;
  letter-spacing: 0.06em;
  color: #2563eb;
  text-transform: uppercase;
  margin-bottom: 3px;
}
h1.doc-title {
  font-size: 19pt;
  line-height: 1.28;
  color: #0f172a;
  margin: 0 0 4px 0;
  font-weight: 800;
}
.doc-subtitle {
  font-size: 10.5pt;
  color: #64748b;
  margin: 0 0 6px 0;
}
.meta-bar {
  font-size: 8.8pt;
  color: #64748b;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}
.kmap-card {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-left: 4px solid #2563eb;
  border-radius: 6px;
  padding: 12px 16px;
  margin-bottom: 16px;
  break-inside: avoid;
}
.kmap-title {
  font-size: 11pt;
  font-weight: 700;
  color: #2563eb;
  margin: 0 0 8px 0;
}
.kmap-node {
  font-weight: 700;
  color: #0f172a;
  margin-top: 5px;
  font-size: 10pt;
}
.kmap-children {
  margin: 2px 0 4px 16px;
  padding: 0;
  list-style: none;
}
.kmap-children li {
  font-size: 9.4pt;
  color: #334155;
  line-height: 1.5;
  position: relative;
  padding-left: 14px;
}
.kmap-children li::before {
  content: "├─";
  font-family: Consolas, monospace;
  color: #94a3b8;
  position: absolute;
  left: 0;
}
.kmap-children li:last-child::before {
  content: "└─";
}
.section-block {
  margin-bottom: 16px;
}
.section-hdr {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  border-bottom: 1px solid #e2e8f0;
  padding-bottom: 4px;
  margin: 14px 0 8px 0;
  break-after: avoid;
}
.section-hdr h2 {
  font-size: 13pt;
  font-weight: 700;
  color: #0f172a;
  margin: 0;
}
.ts-badge {
  font-size: 8.8pt;
  font-weight: 600;
  color: #2563eb;
  background: #eff6ff;
  padding: 1px 8px;
  border-radius: 999px;
  white-space: nowrap;
}
ul.points {
  margin: 6px 0 8px 0;
  padding-left: 18px;
}
ul.points li {
  margin-bottom: 4.5px;
}
ul.points li::marker {
  color: #2563eb;
  font-weight: bold;
}
code {
  font-family: Consolas, "JetBrains Mono", "SFMono-Regular", monospace;
  font-size: 9.2pt;
  background: #f1f5f9;
  color: #b91c1c;
  padding: 1px 5px;
  border-radius: 3px;
}
pre.code-box {
  background: #0f172a;
  color: #f8fafc;
  font-family: Consolas, "JetBrains Mono", monospace;
  font-size: 8.8pt;
  line-height: 1.5;
  padding: 10px 14px;
  border-radius: 6px;
  overflow-x: auto;
  margin: 8px 0;
  break-inside: avoid;
  white-space: pre-wrap;
  word-break: break-word;
}
pre.code-box .code-lang {
  display: block;
  font-size: 7.8pt;
  color: #94a3b8;
  margin-bottom: 4px;
  text-transform: uppercase;
}
.formula-box {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 5px;
  padding: 8px 14px;
  margin: 8px 0;
  text-align: center;
  font-size: 11.2pt;
  color: #0f172a;
  break-inside: avoid;
}
.math-expr {
  font-family: "Cambria Math", "Times New Roman", "STIX Two Math", serif;
  font-style: italic;
}
.math-expr .mfn, .math-expr .mrm { font-style: normal; }
.math-expr .mbf { font-style: normal; font-weight: 700; }
.mfrac {
  display: inline-flex;
  flex-direction: column;
  vertical-align: middle;
  text-align: center;
  padding: 0 3px;
  font-size: 0.92em;
}
.mfrac .mnum {
  border-bottom: 1px solid #0f172a;
  padding: 0 2px 1px 2px;
  line-height: 1.15;
}
.mfrac .mden {
  padding: 1px 2px 0 2px;
  line-height: 1.15;
}
.msqrt .mrad {
  border-top: 1px solid #0f172a;
  padding-top: 1px;
}
table.three-line {
  width: 100%;
  border-collapse: collapse;
  margin: 9px 0;
  font-size: 9.4pt;
  break-inside: avoid;
}
table.three-line thead tr {
  border-top: 1.8px solid #0f172a;
  border-bottom: 1px solid #475569;
  background: #f1f5f9;
}
table.three-line th {
  text-align: left;
  padding: 6px 10px;
  font-weight: 700;
  color: #0f172a;
}
table.three-line td {
  padding: 5.5px 10px;
  border-bottom: 0.5px solid #e2e8f0;
}
table.three-line tbody tr:nth-child(even) { background: #f8fafc; }
table.three-line tbody tr:last-child td { border-bottom: 1.8px solid #0f172a; }
figure.frame-fig {
  margin: 10px auto;
  text-align: center;
  break-inside: avoid;
}
figure.frame-fig img {
  max-width: 92%;
  max-height: 290px;
  width: auto;
  height: auto;
  border-radius: 5px;
  border: 1px solid #cbd5e1;
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.07);
}
figure.frame-fig figcaption {
  font-size: 8.8pt;
  color: #64748b;
  margin-top: 4px;
}
.callout {
  padding: 8px 13px;
  border-radius: 5px;
  margin: 8px 0;
  font-size: 9.6pt;
  break-inside: avoid;
}
.callout.exam_focus {
  background: #eff6ff;
  border-left: 3.5px solid #2563eb;
}
.callout.exam_focus .co-title { color: #1d4ed8; font-weight: 700; }
.callout.pitfall {
  background: #fffbeb;
  border-left: 3.5px solid #d97706;
}
.callout.pitfall .co-title { color: #b45309; font-weight: 700; }
.callout.tip {
  background: #ecfdf5;
  border-left: 3.5px solid #059669;
}
.callout.tip .co-title { color: #047857; font-weight: 700; }
.quiz-box {
  margin-top: 16px;
  padding-top: 8px;
  border-top: 1.5px solid #cbd5e1;
  break-inside: avoid;
}
.quiz-box h2 {
  font-size: 12.5pt;
  color: #0f172a;
  margin: 0 0 8px 0;
}
.quiz-item {
  margin-bottom: 7px;
}
.quiz-q {
  font-weight: 700;
  color: #0f172a;
  font-size: 9.8pt;
}
.quiz-a {
  font-size: 9.2pt;
  color: #475569;
  margin-left: 16px;
}
"""


def _image_to_data_uri(img_path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(img_path))
    if not mime:
        mime = "image/jpeg"
    b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_print_html(payload: dict, base_dir: Path, include_quiz: bool = True) -> str:
    title = payload.get("title") or "未命名课程笔记"
    subtitle = payload.get("subtitle") or ""
    meta = payload.get("meta") or {}
    source_url = meta.get("source_url") or ""
    subject_tag = meta.get("subject_tag") or meta.get("platform") or "NoteEasy 视频精编笔记"

    out: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        f"<title>{html.escape(title)}</title>",
        f"<style>{PRINT_CSS}</style></head><body>",
        '<header class="header-banner">',
        f'<div class="subject-tag">{html.escape(str(subject_tag))}</div>',
        f'<h1 class="doc-title">{html.escape(title)}</h1>',
    ]
    if subtitle:
        out.append(f'<div class="doc-subtitle">{html.escape(subtitle)}</div>')

    meta_spans: list[str] = []
    if meta.get("platform"):
        meta_spans.append(f"<span>平台：{html.escape(str(meta['platform']))}</span>")
    if meta.get("speaker"):
        meta_spans.append(f"<span>主讲：{html.escape(str(meta['speaker']))}</span>")
    if meta.get("duration"):
        meta_spans.append(f"<span>时长：{html.escape(str(meta['duration']))}</span>")
    meta_spans.append(f"<span>日期：{html.escape(str(meta.get('date') or date.today().isoformat()))}</span>")
    if source_url:
        meta_spans.append(f'<span><a href="{html.escape(source_url)}">原视频链接 &#8599;</a></span>')
    out.append(f'<div class="meta-bar">{"".join(meta_spans)}</div></header>')

    # Knowledge Map
    kmap = payload.get("knowledge_map") or []
    if kmap:
        out.append('<section class="kmap-card"><div class="kmap-title">考前知识脉络</div>')
        for idx, entry in enumerate(kmap, start=1):
            if isinstance(entry, str):
                node_title, children = entry, []
            else:
                node_title = entry.get("node") or entry.get("title") or ""
                children = entry.get("children") or entry.get("items") or []
            out.append(f'<div class="kmap-node">{idx}. {render_inline_html(str(node_title))}</div>')
            if children:
                out.append('<ul class="kmap-children">')
                for ch in children:
                    out.append(f"<li>{render_inline_html(str(ch))}</li>")
                out.append("</ul>")
        out.append("</section>")

    # Core Sections
    fig_counter = 1
    for sec_idx, sec_item in enumerate(payload.get("sections") or []):
        sec_title = sec_item.get("title") or f"考点 {sec_idx + 1}"
        ts_sec = sec_item.get("timestamp_sec")
        ts_label = sec_item.get("timestamp_label") or (
            format_timestamp(float(ts_sec)) if ts_sec is not None else ""
        )
        jump_url = sec_item.get("jump_url") or (
            build_jump_url(source_url, float(ts_sec)) if (source_url and ts_sec is not None) else ""
        )

        out.append('<section class="section-block"><div class="section-hdr">')
        out.append(f"<h2>{html.escape(sec_title)}</h2>")
        if ts_label:
            if jump_url:
                out.append(f'<a class="ts-badge" href="{html.escape(jump_url)}">&#9201; {html.escape(ts_label)} 原片回看</a>')
            else:
                out.append(f'<span class="ts-badge">&#9201; {html.escape(ts_label)}</span>')
        out.append("</div>")

        points = sec_item.get("points") or []
        if points:
            out.append('<ul class="points">')
            for pt in points:
                out.append(f"<li>{render_inline_html(str(pt))}</li>")
            out.append("</ul>")

        for formula in sec_item.get("formulas") or []:
            out.append(f'<div class="formula-box">{latex_to_math_html(str(formula))}</div>')

        for cb in sec_item.get("code_blocks") or []:
            code_text = cb.get("code", "") if isinstance(cb, dict) else str(cb)
            lang = cb.get("language", "") if isinstance(cb, dict) else ""
            if not code_text.strip():
                continue
            lang_html = f'<span class="code-lang">{html.escape(lang)}</span>' if lang else ""
            out.append(f'<pre class="code-box">{lang_html}{html.escape(code_text.rstrip())}</pre>')

        tbl_spec = sec_item.get("table")
        if isinstance(tbl_spec, dict) and tbl_spec.get("headers") and tbl_spec.get("rows"):
            out.append('<table class="three-line"><thead><tr>')
            for h in tbl_spec["headers"]:
                out.append(f"<th>{render_inline_html(str(h))}</th>")
            out.append("</tr></thead><tbody>")
            for row in tbl_spec["rows"]:
                out.append("<tr>")
                for cell_val in row:
                    out.append(f"<td>{render_inline_html(str(cell_val))}</td>")
                out.append("</tr>")
            out.append("</tbody></table>")

        for fr_item in sec_item.get("frames") or []:
            img_path = resolve_image_path(fr_item.get("image_path", ""), base_dir)
            if not img_path:
                continue
            data_uri = _image_to_data_uri(img_path)
            cap_text = fr_item.get("caption") or f"图 {fig_counter}：关键帧画面"
            if not cap_text.startswith("图"):
                cap_text = f"图 {fig_counter}：{cap_text}"
            f_ts = fr_item.get("timestamp_label") or ts_label
            f_url = fr_item.get("jump_url") or jump_url
            ts_html = ""
            if f_ts:
                ts_html = (
                    f' <a href="{html.escape(f_url)}">[{html.escape(f_ts)}]</a>'
                    if f_url
                    else f" [{html.escape(f_ts)}]"
                )
            out.append(
                f'<figure class="frame-fig"><img src="{data_uri}" alt="{html.escape(cap_text)}">'
                f"<figcaption>{html.escape(cap_text)}{ts_html}</figcaption></figure>"
            )
            fig_counter += 1

        callout = sec_item.get("callout")
        if isinstance(callout, dict) and callout.get("text"):
            kind = (callout.get("kind") or "exam_focus").lower()
            if kind not in ("exam_focus", "pitfall", "tip"):
                kind = "exam_focus"
            default_lbl = {"pitfall": "易错警示", "tip": "解题技巧"}.get(kind, "必考重点")
            lbl = callout.get("title") or default_lbl
            out.append(
                f'<div class="callout {kind}"><span class="co-title">▎{html.escape(lbl)}：</span>'
                f'{render_inline_html(str(callout["text"]))}</div>'
            )

        out.append("</section>")

    quiz_items = payload.get("quiz") or []
    if include_quiz and quiz_items:
        out.append('<section class="quiz-box"><h2>考前快速自测</h2>')
        for q_idx, q_item in enumerate(quiz_items, start=1):
            out.append(
                f'<div class="quiz-item">'
                f'<div class="quiz-q">Q{q_idx}. {render_inline_html(str(q_item.get("question", "")))}</div>'
                f'<div class="quiz-a"><strong>解析：</strong>{render_inline_html(str(q_item.get("answer", "")))}</div>'
                f"</div>"
            )
        out.append("</section>")

    out.append("</body></html>")
    return "\n".join(out)


def export_pdf_via_chromium(
    html_str: str,
    out_pdf: Path,
    browser_bin: str,
    warnings: list[str] | None = None,
) -> bool:
    """Render HTML string to vector PDF using ASCII temp paths so CJK filenames never trip Chromium CLI."""
    with tempfile.TemporaryDirectory(prefix="noteeasy_pdf_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_html = tmp_root / "note.html"
        tmp_pdf = tmp_root / "note.pdf"
        tmp_html.write_text(html_str, encoding="utf-8")

        html_uri = tmp_html.resolve().as_uri()
        last_err = ""
        for headless_flag in ("--headless=new", "--headless"):
            cmd = [
                browser_bin,
                headless_flag,
                "--disable-gpu",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--no-pdf-header-footer",
                f"--print-to-pdf={tmp_pdf}",
                html_uri,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=35,
                )
                if tmp_pdf.is_file() and tmp_pdf.stat().st_size > 1024:
                    out_pdf.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(tmp_pdf, out_pdf)
                    return True
                last_err = (proc.stderr or "").strip()[:180] or f"exit_code={proc.returncode}"
            except Exception as exc:
                last_err = str(exc)
        if last_err:
            msg = f"Chromium Headless PDF 导出失败，尝试降级通道: {last_err}"
            _LOG.warning(msg)
            if warnings is not None:
                warnings.append(msg)
    return False


def export_pdf_via_windows_com(docx_path: Path, out_pdf: Path, warnings: list[str] | None = None) -> bool:
    """Fallback on Windows when no Chromium browser exists: export .docx via Word or WPS COM."""
    if platform.system() != "Windows":
        return False
    ps_script = f"""
$docx = '{str(docx_path.resolve()).replace("'", "''")}'
$pdf  = '{str(out_pdf.resolve()).replace("'", "''")}'
foreach ($prog in @('Word.Application', 'Kwps.Application')) {{
    try {{
        $app = New-Object -ComObject $prog
        $app.Visible = $false
        $app.DisplayAlerts = 0
        $doc = $app.Documents.Open($docx, $false, $true)
        $doc.ExportAsFixedFormat($pdf, 17)
        $doc.Close($false)
        $app.Quit()
        if (Test-Path $pdf) {{ exit 0 }}
    }} catch {{}}
}}
exit 1
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
        )
        if proc.returncode == 0 and out_pdf.is_file() and out_pdf.stat().st_size > 1024:
            return True
        msg = f"Windows Office/WPS COM 导出 PDF 未成功 (code={proc.returncode})"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
    except Exception as exc:
        msg = f"Windows Office/WPS COM 导出异常: {exc}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
    return False


def export_pdf_via_pymupdf(html_str: str, out_pdf: Path, warnings: list[str] | None = None) -> bool:
    """Cross-platform pure-Python fallback using PyMuPDF Story HTML layout."""
    try:
        import pymupdf

        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        story = pymupdf.Story(html=html_str)
        writer = pymupdf.DocumentWriter(str(out_pdf))
        mediabox = pymupdf.paper_rect("a4")
        where = mediabox + (42, 42, -42, -42)
        more = True
        while more:
            device = writer.begin_page(mediabox)
            more, _ = story.place(where)
            story.draw(device)
            writer.end_page()
        writer.close()
        return out_pdf.is_file() and out_pdf.stat().st_size > 1024
    except Exception as exc:
        msg = f"PyMuPDF Story PDF 兜底导出失败: {exc}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
        return False


def enrich_pdf_bookmarks_and_footer(
    pdf_path: Path,
    payload: dict,
    include_quiz: bool = True,
    warnings: list[str] | None = None,
) -> int:
    """Inject clickable PDF sidebar outline bookmarks (TOC) and clean page number footers via PyMuPDF."""
    try:
        import pymupdf

        heading_targets: list[str] = []
        if payload.get("knowledge_map"):
            heading_targets.append("考前知识脉络")
        for idx, sec in enumerate(payload.get("sections") or [], start=1):
            heading_targets.append(sec.get("title") or f"考点 {idx}")
        if include_quiz and payload.get("quiz"):
            heading_targets.append("考前快速自测")

        tmp_out = pdf_path.with_suffix(".enriched.pdf")
        with pymupdf.open(str(pdf_path)) as doc:
            total_pages = len(doc)
            toc: list[list] = []
            cursor_page = 0

            for h_title in heading_targets:
                probe_key = h_title[:18].strip()
                found_page = None
                found_y = 36.0
                for p_idx in range(cursor_page, total_pages):
                    hits = doc[p_idx].search_for(probe_key)
                    if hits:
                        found_page = p_idx + 1
                        found_y = max(18.0, float(hits[0].y0) - 8.0)
                        cursor_page = p_idx
                        break
                if found_page is None:
                    for p_idx in range(0, cursor_page):
                        hits = doc[p_idx].search_for(probe_key)
                        if hits:
                            found_page = p_idx + 1
                            found_y = max(18.0, float(hits[0].y0) - 8.0)
                            break
                if found_page is not None:
                    toc.append([1, h_title, found_page, {"kind": pymupdf.LINK_GOTO, "to": pymupdf.Point(36, found_y)}])

            if toc:
                doc.set_toc(toc)

            # Stamp clean centered page number footer on every page
            for p_idx, page in enumerate(doc, start=1):
                rect = page.rect
                footer_box = pymupdf.Rect(36, rect.height - 28, rect.width - 36, rect.height - 10)
                page.insert_textbox(
                    footer_box,
                    f"NoteEasy  ·  {p_idx} / {total_pages}",
                    fontsize=8.2,
                    fontname="helv",
                    color=(0.55, 0.62, 0.71),
                    align=pymupdf.TEXT_ALIGN_CENTER,
                )

            doc.save(str(tmp_out), garbage=3, deflate=True)

        shutil.move(str(tmp_out), str(pdf_path))
        return len(toc)
    except Exception as exc:
        msg = f"PDF 书签大纲与页码注入失败: {exc}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
        return 0


def build_markdown(payload: dict, out_md: Path, base_dir: Path, include_quiz: bool = True) -> None:
    """Export Obsidian / Notion friendly Markdown with standard LaTeX math and local keyframe links."""
    title = payload.get("title") or "未命名课程笔记"
    subtitle = payload.get("subtitle") or ""
    meta = payload.get("meta") or {}
    source_url = meta.get("source_url") or ""

    lines: list[str] = [f"# {title}"]
    if subtitle:
        lines.append(f"> {subtitle}")
    meta_parts = []
    if meta.get("platform"):
        meta_parts.append(f"**平台**：{meta['platform']}")
    if meta.get("speaker"):
        meta_parts.append(f"**主讲**：{meta['speaker']}")
    if meta.get("duration"):
        meta_parts.append(f"**时长**：{meta['duration']}")
    if source_url:
        meta_parts.append(f"[原视频链接]({source_url})")
    if meta_parts:
        lines.append("\n" + " | ".join(meta_parts) + "\n")

    kmap = payload.get("knowledge_map") or []
    if kmap:
        lines.append("## 考前知识脉络\n")
        for idx, entry in enumerate(kmap, start=1):
            node = entry if isinstance(entry, str) else (entry.get("node") or entry.get("title") or "")
            children = [] if isinstance(entry, str) else (entry.get("children") or [])
            lines.append(f"{idx}. **{node}**")
            for ch in children:
                lines.append(f"   - {ch}")
        lines.append("")

    md_assets = out_md.parent / f"{out_md.stem}_assets"
    fig_idx = 1
    for s_idx, sec in enumerate(payload.get("sections") or [], start=1):
        s_title = sec.get("title") or f"考点 {s_idx}"
        ts_sec = sec.get("timestamp_sec")
        ts_lbl = sec.get("timestamp_label") or (format_timestamp(float(ts_sec)) if ts_sec is not None else "")
        j_url = sec.get("jump_url") or (build_jump_url(source_url, float(ts_sec)) if (source_url and ts_sec is not None) else "")
        hdr_link = f" ([⏱ {ts_lbl}]({j_url}))" if (ts_lbl and j_url) else (f" (`{ts_lbl}`)" if ts_lbl else "")
        lines.append(f"## {s_title}{hdr_link}\n")

        for pt in sec.get("points") or []:
            lines.append(f"- {pt}")
        if sec.get("points"):
            lines.append("")

        for fm in sec.get("formulas") or []:
            lines.append(f"$$\n{str(fm).strip().strip('$')}\n$$\n")

        for cb in sec.get("code_blocks") or []:
            code_txt = cb.get("code", "") if isinstance(cb, dict) else str(cb)
            lang = cb.get("language", "") if isinstance(cb, dict) else ""
            if code_txt.strip():
                lines.append(f"```{lang}\n{code_txt.rstrip()}\n```\n")

        tbl = sec.get("table")
        if isinstance(tbl, dict) and tbl.get("headers") and tbl.get("rows"):
            hdrs = [str(h) for h in tbl["headers"]]
            lines.append("| " + " | ".join(hdrs) + " |")
            lines.append("| " + " | ".join(["---"] * len(hdrs)) + " |")
            for row in tbl["rows"]:
                lines.append("| " + " | ".join(str(v) for v in row) + " |")
            lines.append("")

        for fr in sec.get("frames") or []:
            img_p = resolve_image_path(fr.get("image_path", ""), base_dir)
            if not img_p:
                continue
            md_assets.mkdir(parents=True, exist_ok=True)
            copied = md_assets / f"fig_{fig_idx:02d}{img_p.suffix}"
            shutil.copy2(img_p, copied)
            cap = fr.get("caption") or f"图 {fig_idx}"
            rel_img = f"./{md_assets.name}/{copied.name}"
            lines.append(f"![{cap}]({rel_img})\n*{cap}*\n")
            fig_idx += 1

        callout = sec.get("callout")
        if isinstance(callout, dict) and callout.get("text"):
            kind = (callout.get("kind") or "exam_focus").lower()
            alert = "WARNING" if kind == "pitfall" else ("TIP" if kind == "tip" else "IMPORTANT")
            lbl = callout.get("title") or ("易错警示" if kind == "pitfall" else "必考重点")
            lines.append(f"> [!{alert}] {lbl}\n> {callout['text']}\n")

    if include_quiz and payload.get("quiz"):
        lines.append("## 考前快速自测\n")
        for qi, q_item in enumerate(payload["quiz"], start=1):
            lines.append(f"**Q{qi}. {q_item.get('question', '')}**")
            lines.append(f"- **解析**：{q_item.get('answer', '')}\n")

    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def render_pdf_previews(
    pdf_path: Path,
    preview_dir: Path,
    max_pages: int = 6,
    warnings: list[str] | None = None,
) -> tuple[list[str], str | None]:
    """Render first N PDF pages to PNGs AND stitch a single 2-column preview_sheet.png for 1-call Agent QA."""
    try:
        import pymupdf

        preview_dir.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        thumbs: list[Image.Image] = []
        with pymupdf.open(str(pdf_path)) as doc:
            for idx in range(min(len(doc), max_pages)):
                pix = doc[idx].get_pixmap(dpi=144)
                p_out = preview_dir / f"page_{idx + 1:02d}.png"
                pix.save(str(p_out))
                paths.append(str(p_out.resolve()))
                with Image.open(p_out) as im:
                    rgb = im.convert("RGB")
                    tw = 620
                    th = int(round(rgb.height * (tw / float(max(1, rgb.width)))))
                    thumbs.append(rgb.resize((tw, th), Image.Resampling.LANCZOS))

        sheet_path: str | None = None
        if thumbs:
            cols = 1 if len(thumbs) == 1 else 2
            rows = (len(thumbs) + cols - 1) // cols
            cw = max(t.width for t in thumbs)
            ch = max(t.height for t in thumbs)
            pad = 16
            sheet = Image.new("RGB", (cols * cw + (cols + 1) * pad, rows * ch + (rows + 1) * pad), (241, 245, 249))
            for i, t in enumerate(thumbs):
                r, c = divmod(i, cols)
                sheet.paste(t, (pad + c * (cw + pad), pad + r * (ch + pad)))
            sp = preview_dir / "preview_sheet.png"
            sheet.save(sp, optimize=True)
            sheet_path = str(sp.resolve())
        return paths, sheet_path
    except Exception as exc:
        msg = f"导出 PDF 页面预览图失败: {exc}"
        _LOG.warning(msg)
        if warnings is not None:
            warnings.append(msg)
        return [], None


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="Render NoteEasy JSON payload into .docx and .pdf")
    parser.add_argument("--input", required=True, help="Path to note_payload.json")
    parser.add_argument(
        "--out-dir",
        help="Directory for output .docx and .pdf (defaults to NOTEEASY_OUTPUT_DIR / noteeasy.local.json / ./output)",
    )
    parser.add_argument("--basename", help="Custom output filename stem (without extension)")
    parser.add_argument("--no-quiz", action="store_true", help="Omit end-of-note self-test quiz (ultra-compact mode)")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Abort rendering if pre-render note validation finds hard errors (missing images, broken LaTeX)",
    )
    parser.add_argument(
        "--with-md",
        action="store_true",
        help="Also export Obsidian/Notion-compatible Markdown (.md) alongside .docx and .pdf",
    )
    parser.add_argument(
        "--skip-if-fresh",
        action="store_true",
        help="Skip re-rendering if existing .docx and .pdf are already newer than the input JSON",
    )
    parser.add_argument(
        "--render-preview",
        action="store_true",
        help="Export PNG page previews and a combined preview_sheet.png for 1-call Agent visual inspection",
    )
    args = parser.parse_args()

    in_path = Path(args.input).resolve()
    payload = json.loads(in_path.read_text(encoding="utf-8-sig"))
    base_dir = in_path.parent

    # Automatic lightweight pre-render quality & alignment validation (0 LLM tokens!)
    probe_cand = base_dir / "probe.json"
    man_cand = base_dir / "frames_manifest.json"
    probe_ctx = json.loads(probe_cand.read_text(encoding="utf-8-sig")) if probe_cand.is_file() else None
    man_ctx = json.loads(man_cand.read_text(encoding="utf-8-sig")) if man_cand.is_file() else None
    validation = validate_payload(payload, base_dir=base_dir, probe_data=probe_ctx, manifest_data=man_ctx)
    if args.strict and not validation["ok"]:
        print(json.dumps({"ok": False, "error": "VALIDATION_FAILED", "validation": validation}, ensure_ascii=False, indent=2))
        return 2

    out_dir = Path(args.out_dir).resolve() if args.out_dir else get_default_output_dir()
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = safe_slug(args.basename or payload.get("title") or "noteeasy_notes")
    docx_out = out_dir / f"{stem}.docx"
    pdf_out = out_dir / f"{stem}.pdf"
    md_out = out_dir / f"{stem}.md"
    include_quiz = not args.no_quiz

    if (
        args.skip_if_fresh
        and docx_out.is_file()
        and pdf_out.is_file()
        and docx_out.stat().st_mtime >= in_path.stat().st_mtime
        and pdf_out.stat().st_mtime >= in_path.stat().st_mtime
    ):
        report = {
            "ok": True,
            "skipped_cached": True,
            "docx_path": str(docx_out),
            "docx_size_kb": round(docx_out.stat().st_size / 1024.0, 1),
            "pdf_path": str(pdf_out),
            "pdf_size_kb": round(pdf_out.stat().st_size / 1024.0, 1),
            "md_path": str(md_out) if md_out.is_file() else None,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    # 1. Build Word (.docx)
    build_docx(payload, docx_out, base_dir=base_dir, include_quiz=include_quiz)

    # 1b. Optional Markdown (.md)
    if args.with_md:
        build_markdown(payload, md_out, base_dir=base_dir, include_quiz=include_quiz)

    # 2. Build PDF (.pdf) via 3-tier cascade
    warnings: list[str] = list(LOCAL_CONFIG_WARNINGS) + list(validation.get("warnings") or [])
    for v_err in validation.get("errors") or []:
        warnings.append(f"[校验提醒] {v_err}")
    html_str = build_print_html(payload, base_dir=base_dir, include_quiz=include_quiz)
    pdf_channel = None
    browser = find_chromium_browser()
    if browser and export_pdf_via_chromium(html_str, pdf_out, browser, warnings=warnings):
        pdf_channel = f"chromium_headless ({Path(browser).name})"
    elif export_pdf_via_windows_com(docx_out, pdf_out, warnings=warnings):
        pdf_channel = "windows_office_com"
    elif export_pdf_via_pymupdf(html_str, pdf_out, warnings=warnings):
        pdf_channel = "pymupdf_story"

    preview_images: list[str] = []
    preview_sheet_path: str | None = None
    page_count = None
    bookmark_count = 0
    if pdf_channel and pdf_out.is_file():
        bookmark_count = enrich_pdf_bookmarks_and_footer(
            pdf_out, payload, include_quiz=include_quiz, warnings=warnings
        )
        try:
            import pymupdf

            with pymupdf.open(str(pdf_out)) as pdoc:
                page_count = len(pdoc)
        except Exception as exc:
            msg = f"读取 PDF 页数失败: {exc}"
            _LOG.warning(msg)
            warnings.append(msg)
        if args.render_preview:
            preview_images, preview_sheet_path = render_pdf_previews(
                pdf_out, out_dir / "preview", warnings=warnings
            )

    report = {
        "ok": docx_out.is_file() and pdf_out.is_file(),
        "skipped_cached": False,
        "docx_path": str(docx_out),
        "docx_size_kb": round(docx_out.stat().st_size / 1024.0, 1) if docx_out.is_file() else 0,
        "pdf_path": str(pdf_out) if pdf_out.is_file() else None,
        "pdf_size_kb": round(pdf_out.stat().st_size / 1024.0, 1) if pdf_out.is_file() else 0,
        "pdf_channel": pdf_channel,
        "pdf_page_count": page_count,
        "pdf_bookmarks": bookmark_count,
        "md_path": str(md_out) if (args.with_md and md_out.is_file()) else None,
        "preview_sheet_path": preview_sheet_path,
        "preview_images": preview_images,
        "validation": validation,
        "warnings": warnings,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
