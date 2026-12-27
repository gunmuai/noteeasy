---
name: noteeasy
description: >-
  Use this skill whenever the user sends an online video URL (Bilibili / B站网课,
  YouTube, university MOOC / 慕课 / 录播课, or direct .mp4/.m3u8 link) and wants
  study notes, exam review sheets, lecture summaries, PPT/chalkboard keyframe
  captures, or Word (.docx) and PDF (.pdf) video notes. Extracts HD keyframes
  remotely in seconds via FFmpeg HTTP Range / HLS segment seeking without
  downloading the full video, caches stages by video ID for instant resume,
  stitches contact sheets to minimize context tokens, and outputs concise Word
  (.docx) + print-grade bookmarked PDF (.pdf) study notes.
---

# NoteEasy — 在线视频秒级远程抽帧与精编笔记（Word + PDF）

`noteeasy` 专为**期末突击大学生、不想手抄板书的学习者、以及没时间刷完长视频却需要直接靠笔记吃透核心知识的人群**设计。

核心原则：
1. **绝不下载整部视频**：全程使用 FFmpeg HTTP Range / HLS 单分片按时间戳拉取数百 KB 数据截出高清帧；
2. **断点缓存与低 Token 预算**：所有中间产物按 `平台_视频ID_分P` 自动缓存、支持断点续跑；通过**关键帧拼图（`contact_sheet.jpg`）+ 字幕结构化速览（`transcript_digest.md`）+ 预览拼图（`preview_sheet.png`）**，将整节课压缩到 **4~5 次工具调用**完成，避免长课撑爆上下文；
3. **绝不水字数与冗余复读**：顶部只放清晰的**考前知识脉络**，正文直奔图文核心考点，同步交付可编辑 `.docx` 与带目录书签的印刷级 `.pdf`。

> 本文件中所有脚本路径均相对于本 `SKILL.md` 所在目录（记为 `<SKILL_DIR>`）。Windows 上优先使用 `py` 调用 Python，切勿裸调 Windows Store 占位 `python`。

---

## 低 Token 高效四步工作流（支持断点续跑）

### 第 0 步（首次或环境异常时）：环境自检与可选 ASR 引导
```bash
py "<SKILL_DIR>/scripts/doctor.py" --install
```
- 会自动检测系统或 `imageio-ffmpeg` 内置的 FFmpeg、PDF 通道、离线 RapidOCR 以及可选 ASR 语音转写安装指引（支持 `pip install -e ".[asr]"`、`requirements-asr.txt` 或隔离 Python 3.12 venv）。

---

### 第 1 步：一键探流 + 远程抽帧 + 生成拼图（`prepare_video.py`）

优先直接调用一键准备脚本（自动按视频 ID 建立可复用缓存目录，遇到已抽取的时间点帧与 OCR 自动跳过，过期流链接仅刷新直链而不重跑字幕/ASR）：

```bash
# 多模态宿主模型（Gemini / Claude / GPT-4o / GLM-4V / Qwen-VL）
py "<SKILL_DIR>/scripts/prepare_video.py" --url "<VIDEO_URL>"

# 仅截取长课中的指定片段（例如只要 10:00 到 25:00 的内容）
py "<SKILL_DIR>/scripts/prepare_video.py" --url "<VIDEO_URL>" --range "10:00-25:00"

# 纯文本宿主模型（DeepSeek-V3 / R1 等）追加 --ocr 自动附带板书/PPT 识别文本
py "<SKILL_DIR>/scripts/prepare_video.py" --url "<VIDEO_URL>" --ocr
```

**特殊场景处理**（详阅 [platform-playbook.md](./references/platform-playbook.md)）：
- **大课片段切片（`--range`）**：用户只需某一段内容（如“只整理 10:00-25:00 的洛必达法则”）时，直接传 `--range "10:00-25:00"`，缓存按区间独立隔离，进度与 ETA 实时输出至 `stderr`（不污染 `stdout` JSON）。
- **多P合集选集**：用户发来合集总链接且未指明哪一集时，先运行 `py "<SKILL_DIR>/scripts/probe_video.py" --url "<VIDEO_URL>" --list-pages`（B站 0.2 秒返回全部小节标题与时长）。
- **无字幕纯口播课**：可追加 `--auto-asr` 仅流式拉取极小低码率音频转写带时间轴字幕。
- **B站 1080P 与 AI 字幕**：如返回访客模式警告且用户需要读取 B站官方 AI 字幕，可运行 `auth_bilibili.py --generate` 展示二维码扫码一次永久缓存。
- **动态 SPA 学校慕课**（中国大学MOOC / 学堂在线 / 超星）：若返回 `DYNAMIC_SPA_STREAM_NEEDS_BROWSER`，用宿主浏览器工具打开课程页（遇登录页暂停由用户自行登录），提取 `.m3u8` / `.mp4` 流地址后通过 `--stream-url` 传给 `prepare_video.py`。
- **断点续跑**：如果 `prepare_video.py` 返回 `existing_note_payload_path` 非空且用户并非要求重写内容，可直接跳到第 3 步渲染，无需重新消耗 Token 写 JSON！

---

### 第 2 步：极省上下文的 1~2 次集中读图与读摘要

**严禁逐张调用 10+ 次 `read_file` 查看所有单独高清帧，严禁对 2 小时大课直接全量读入数万字原始字幕！** 按以下预算控制上下文：

1. **看图只先读 1 张拼图**：用 `read_file` 查看 `prepare_video.py` 返回的 **`contact_sheet_path`（`contact_sheet.jpg`）**，在一张带编号 `#1 [MM:SS]` 的九宫格拼图里瞬间筛选：
   - 踢掉讲师纯人像、片头封面、无信息过渡页；
   - **只有**当某 1~2 张关键板书上的手写小字/下标在拼图中看不清时，才单独 `read_file` 那 1~2 张原始高清帧；
   - 若某张板书只写了一半，单独补抽该时间点后 15~25 秒（自动命中已有缓存，不重抽其他帧）：
     ```bash
     py "<SKILL_DIR>/scripts/extract_frames.py" --probe-json "<JOB_DIR>/probe.json" --timestamps "05:45" --no-dedup --out-dir "<JOB_DIR>"
     ```
2. **读字幕按长度分级**：
   - 优先 `read_file` 读取 `recommended_transcript_file`：短视频自动指向 `transcript.txt`，长课（> 60 行）自动指向高度浓缩的 **`transcript_digest.md`**（含章节范围与 `L起-L止` 行号索引）；
   - 仅针对需要精读推导细节的 1~2 个章节，按 `StartLine` / `EndLine` 局部读取 `transcript.txt`。

---

### 第 3 步：撰写高密度 `<JOB_DIR>/note_payload.json`

严格遵守 [note-schema.md](./references/note-schema.md) 的字段规范与**反冗余铁律**：
- **顶部只放「考前知识脉络」（`knowledge_map`）**：2~5 个主干节点 + 树状子节点串起全课骨架（半页内），严禁前后再写空洞摘要或文末重复速记表。
- **正文按知识模块精讲（`sections`）**：配可点击原片时间跳转、干货要点、标准 LaTeX 公式/代码块/三线表，每节精选 **1~2 张** 确认有价值的原始高清帧（填写 `frames` 中的原图路径，不要填拼图路径）。
- **克制提示框（`callout`）与轻量自测（`quiz`）**：只在真高频考点或真易错点放 1 条提示框；文末附 2~4 道精炼考题（极简模式可传 `--no-quiz`）。

---

### 第 4 步：自动质量校验 + 双通道渲染 Word + PDF 并 1 次拼图视觉验收（`render_notes.py`）

```bash
# 可省略 --out-dir（自动读取 NOTEEASY_OUTPUT_DIR 或 noteeasy.local.json 中的默认输出目录）
py "<SKILL_DIR>/scripts/render_notes.py" --input "<JOB_DIR>/note_payload.json" --render-preview
```
- **零 Token 自动质量校验**：渲染前自动调用 `validate_notes.py` 核对 LaTeX 花括号与 `$` 闭合、检查插图文件是否存在、拦截误填 `contact_sheet.jpg`、并对照 `probe.json` / `frames_manifest.json` 提示插图时间跨度异常或大段未覆盖课程区间（需严格阻断时可追加 `--strict`）。
- 一次同步产出同名 `.docx`（原生真上下标公式）与 `.pdf`（自动注入侧边栏目录书签 + 页码），如需 Obsidian/Notion 版可追加 `--with-md`。
- **1 次视觉质检**：直接用 `read_file` 查看返回的 **`preview_sheet_path`（`preview_sheet.png`）** 一次通览全部页面版式，确认无乱码、无黑屏废片、无断页异常后，即可向用户交付 `.docx` 与 `.pdf` 文件链接。
