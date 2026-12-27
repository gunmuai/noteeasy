---
name: noteeasy
description: >-
  Use this skill whenever the user sends an online video URL (Bilibili / B站网课,
  YouTube, university MOOC / 慕课 / 录播课, or direct .mp4/.m3u8 link) and wants
  study notes, exam review sheets, lecture summaries, PPT/chalkboard keyframe
  captures, or Word (.docx) and PDF (.pdf) video notes. Extracts HD keyframes
  remotely in seconds via FFmpeg HTTP Range / HLS segment seeking without
  downloading the full video, filters duplicate/black frames via perceptual
  dHash, and outputs concise, high-density Word (.docx) + print-grade PDF (.pdf)
  study notes.
---

# NoteEasy — 在线视频秒级远程抽帧与精编笔记（Word + PDF）

`noteeasy` 专为**期末突击大学生、不想手抄板书的学习者、以及没时间刷完长视频却需要直接靠笔记吃透核心知识的人群**设计。

核心原则：**绝不下载整部视频**（全程使用 FFmpeg HTTP Range / HLS 单分片按时间戳拉取数百 KB 数据截出高清帧），**绝不水字数与冗余复读**（顶部只放清晰的**考前知识脉络**，正文直奔图文核心考点，同步交付可编辑 `.docx` 与印刷级 `.pdf`）。

> 本文件中所有脚本路径均相对于本 `SKILL.md` 所在目录（记为 `<SKILL_DIR>`）。在 Windows 上调用 Python 时请优先使用 `py`（或通过 `doctor.py` 确认的解释器），切勿裸调 Windows Store 占位 `python`。

---

## 标准四步工作流

### 第 0 步（首次或异常时）：环境快检
不确定依赖是否齐全时运行：
```bash
py "<SKILL_DIR>/scripts/doctor.py" --install
```
- 脚本会自动定位系统或 `imageio-ffmpeg` 内置的 `ffmpeg` 二进制及本机 Chromium/Office/PyMuPDF PDF 通道。

---

### 第 1 步：解析视频流、章节与字幕（`probe_video.py`）

为当前任务建立一个干净的临时工作目录 `<WORK_DIR>`，运行：

```bash
# 若用户发来的是多P网课合集且未指明第几集，可先秒级列出全部分P目录供选集或按需处理
py "<SKILL_DIR>/scripts/probe_video.py" --url "<VIDEO_URL>" --list-pages

# 解析目标视频（若遇到无字幕纯口播课且配置了语音转写后端，可加 --auto-asr 自动提取紧凑音频转写字幕）
py "<SKILL_DIR>/scripts/probe_video.py" --url "<VIDEO_URL>" --out-dir "<WORK_DIR>"
```

**三大平台实战分支处理**（详阅 [platform-playbook.md](./references/platform-playbook.md)）：
1. **B站网课（Bilibili）**：
   - 分P视频（如 `?p=3`）会自动识别对应分P，也可显式传 `--page 3`。
   - 若返回警告提示当前为**未登录访客模式（限 360P/480P 且隐藏 AI 字幕 `ai-zh`）**：
     - 优先询问用户是否愿意花 5 秒扫码解锁 **1080P 高清板书 + 官方 AI 字幕**（运行 `py "<SKILL_DIR>/scripts/auth_bilibili.py" --generate`，将生成的二维码图片展示给用户扫码，随后运行 `--poll` 即可永久缓存在本地 `~/.noteeasy/cookies/bilibili.txt`）；
     - 若用户希望免扫码立刻出笔记，直接继续第 2 步（启用 `--discover` 视觉翻页抽帧模式）。
2. **YouTube 课程**：
   - 自动提取视频章节（Chapters）与人工/自动字幕（内置滚动重复行去重），清洗后生成 `<WORK_DIR>/transcript.txt`。
3. **学校慕课（中国大学MOOC / 学堂在线 / 超星 / 校内录播）**：
   - 若 `probe_video.py` 直接抓到 `.m3u8` / `.mp4` 流则直接进入第 2 步；
   - 若返回 `DYNAMIC_SPA_STREAM_NEEDS_BROWSER`（动态加密 SPA 或需校园统一身份认证登录）：调用你的 **Browser 子代理/浏览器工具**打开该课程链接（如需登录请暂停让用户在浏览器完成登录，切勿代填密码），从页面播放器 DOM `<video>` 或网络请求中提取真实的 `.m3u8` / `.mp4` 流地址与 `Referer`，再传给 `--stream-url`：
     ```bash
     py "<SKILL_DIR>/scripts/probe_video.py" --url "<COURSE_PAGE_URL>" --stream-url "<M3U8_OR_MP4_URL>" --title "<课程标题>" --out-dir "<WORK_DIR>"
     ```

---

### 第 2 步：FFmpeg HTTP Range 远程秒级抽帧与视觉清洗（`extract_frames.py`）

根据 `<WORK_DIR>/probe.json` 中的 `has_subtitles` 选择模式：

- **分支 A：有字幕或有章节（精准定点抽帧，推荐）**
  1. 先用 `read_file` 阅读 `<WORK_DIR>/transcript.txt`（及 `probe.json` 的 `chapters`），理解整节课讲了哪几个核心模块，挑选 **6 ~ 12 个** 关键板书/PPT/推导完成时刻的时间戳（**技巧**：选在老师讲完某页核心推导准备翻页前的时间点，而不是刚翻到空白页的第 1 秒！）。
  2. 执行并发 HTTP Range 远程抽帧（自动注入防盗链头、自动裁除画面黑边、自动剔除黑屏与 dHash 重复页）：
     - **若当前宿主模型具备多模态读图能力**（如 Gemini、Claude、GPT-4o、GLM-4V、Qwen-VL、Doubao-Vision、Kimi-Vision）：直接运行抽帧并在第 3 步用 `read_file` 读图；
     - **若当前宿主模型为纯文本模型**（如 `DeepSeek-V3` / `DeepSeek-R1` / `GLM-4` 纯文本版 / `QwQ`）：**务必追加 `--ocr` 参数**（或 `--vision-provider glm`），脚本会自动用本地离线 RapidOCR（或轻量视觉模型）提取每张关键帧上的板书/PPT 文字写入 `frames_manifest.json` 的 `ocr_text` 字段！
     ```bash
     # 多模态模型
     py "<SKILL_DIR>/scripts/extract_frames.py" --probe-json "<WORK_DIR>/probe.json" --timestamps "01:45,05:20,09:50,14:10" --out-dir "<WORK_DIR>"

     # 纯文本模型（DeepSeek-V3 / R1 等）追加 --ocr
     py "<SKILL_DIR>/scripts/extract_frames.py" --probe-json "<WORK_DIR>/probe.json" --timestamps "01:45,05:20,09:50,14:10" --ocr --out-dir "<WORK_DIR>"
     ```

- **分支 B：无字幕网课（稀疏探测 + dHash 翻页捕捉）**
  1. 启用 `--discover` 自动在全片范围做远程稀疏探测，通过 64 位感知哈希捕捉 PPT 翻页/板书切换点（纯文本模型同样追加 `--ocr`）：
     ```bash
     py "<SKILL_DIR>/scripts/extract_frames.py" --probe-json "<WORK_DIR>/probe.json" --discover --max-probes 24 --max-keep 10 --ocr --out-dir "<WORK_DIR>"
     ```
  2. 如某段纯口述重点仅靠画面不够清晰，可追加 `--audio-slice "开始秒:时长秒"` 拉取几百 KB 的 32kbps 极小音频切片辅助理解。

---

### 第 3 步：Agent 多模态看图筛选与高密度 JSON 编撰

1. **必须亲自看图**：读取 `<WORK_DIR>/frames_manifest.json`，使用 `read_file` 逐张检视保留下来的高清帧图片：
   - **剔除废片**：讲师大头特写、片头片尾宣传/二维码、毫无信息量的过渡页一律不放入最终笔记。
   - **半截板书秒级补抽**：如果发现某张关键板书在 `05:20` 只写了一半，立即单独调用 `extract_frames.py --probe-json ... --timestamps "05:45" --no-dedup` 往后顺延 15~30 秒补抽完整板书！
2. **撰写 `<WORK_DIR>/note_payload.json`**：严格遵守 [note-schema.md](./references/note-schema.md) 的字段规范与以下**反冗余铁律**：
   - **顶部只放「考前知识脉络」（`knowledge_map`）**：用 2~5 个主干节点 + 树状子节点把全课知识骨架、概念递进关系串起来（控制在半页以内）。**严禁**在脉络前后再写大段空洞的“课程导读/内容摘要”，也**严禁**在文末再抄一遍重复正文的大速记表。
   - **正文按知识模块精讲（`sections`）**：不按流水账时间切片，按逻辑考点分节；每节附可点击 `timestamp_sec`（自动生成原片秒数跳转链接）、干货要点、标准 LaTeX 公式（`formulas`）或代码块（`code_blocks`）、对比三线表（`table`，按需），每节精选 **1~2 张** 真正承载核心信息的裁切高清图并配一句点明图意的图注。
   - **克制使用提示框（`callout`）**：只有当该节确实存在高频必考题型（`exam_focus`）或期末常踩扣分坑点（`pitfall`）时才加 1 条提示框；平铺直叙的章节不加提示框。
   - **文末轻量自测（`quiz`）**：默认仅附 **2~4 道** 紧扣核心考点的典型考题与简明解析，检验是否真学懂（若用户要求极简模式则在下一步传 `--no-quiz`）。

---

### 第 4 步：双通道渲染 Word + PDF 并做视觉验收（`render_notes.py`）

运行双通道排版器，一次同步产出同名 `.docx`（带原生公式真上下标）与 `.pdf`（自动注入侧边栏章节书签大纲 + 页码页脚），如用户使用 Obsidian/Notion 还可追加 `--with-md` 同步产出 Markdown：

```bash
py "<SKILL_DIR>/scripts/render_notes.py" --input "<WORK_DIR>/note_payload.json" --out-dir "<OUTPUT_DIR>" --render-preview
```

**交付前必做质检**：
1. 检查返回 JSON 中 `ok: true`，确认 `.docx` 与 `.pdf` 均已生成且文件大小正常。
2. 使用 `read_file` 查看 `preview/page_01.png`（及后续 1~2 页预览图），确认：
   - 考前知识脉络紧凑清晰、无车轱辘废话；
   - 公式、代码块、三线表与中文排版无乱码或越界；
   - 关键帧插图清晰、比例协调、无黑屏废片。
3. 在回复中向用户提供最终生成的 **`.docx` 与 `.pdf` 可点击文件链接**，并简要告知本次远程抽帧覆盖的核心考点脉络。
