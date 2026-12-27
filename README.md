# NoteEasy (`noteeasy`)

> **不下载整部视频 · FFmpeg HTTP Range 秒级远程抽帧 · 反冗余高密度排版 · 一键同步产出精美 Word (`.docx`) 与印刷级 PDF (`.pdf`) 学习笔记**

**NoteEasy** 是一个专为 **期末突击大学生、不想手抄板书的学习者、以及没时间刷完冗长网课却希望直接靠笔记掌握核心知识的人群** 打造的 AI Agent Skill（原生适配 Antigravity、Claude Code、Cursor 等支持 `SKILL.md` 的智能体环境）。

只需把一条 **B站网课、YouTube 教程、或大学慕课（MOOC）** 链接发给 AI，NoteEasy 即可在不下载几百 MB 完整视频的前提下，精准定位核心考点时间戳，通过 **FFmpeg HTTP Range / HLS 单分片寻址** 远程拉取极小数据块截取 1080P 高清板书/PPT 画面，经感知哈希（dHash）去重与多模态看图提炼后，同步生成**原生可编辑的 `.docx`** 与**教材印刷级 `.pdf`**。

---

## 核心亮点

- **真正的 FFmpeg HTTP Range 远程秒级抽帧**：前置 `-ss` + `-seekable 1` + 防盗链请求头直连媒体流，单张 1080P 关键帧仅拉取约 **200~600 KB** 数据（HLS `.m3u8` 慕课流仅拉取目标秒数所在的单个 `.ts` 分片），告别漫长的整片下载与磁盘占用。
- **三大主流学习场景全覆盖**：
  - **B站网课（Bilibili）**：支持单集、分P（`?p=N`）、合集，内置 `auth_bilibili.py` 官方二维码扫码会话缓存（突破 Windows 新版浏览器 Cookie `v20` 加密锁，一键解锁 **1080P 高清板书 + 官方 AI 字幕 `ai-zh`**），同时支持免登录访客降级运行。
  - **YouTube 课程**：自动优选 `avc1`（H.264）流加速单帧解码，提取章节（Chapters）并清洗自动滚动字幕重叠行。
  - **学校慕课（MOOC）**：支持 `.m3u8` / `.mp4` 直连与网页媒体流嗅探，配合宿主 Agent 浏览器工具可无缝衔接中国大学MOOC、学堂在线、超星及校内统一认证录播页。
- **智能画面清洗与无字幕兜底**：
  - 64 位 **dHash 感知哈希去重**（同一页板书多次停留时自动保留书写更完整、清晰度更高的一帧）；
  - 自动剔除黑屏、纯白闪屏与低对比度转场帧，自动裁除四周纯黑边（Letterbox Auto-Crop）；
  - 无字幕网课自动切换 `--discover` 稀疏探测翻页点，并支持按需拉取 32kbps 极小音频切片辅助理解。
- **克制、高密度、零废话的双格式文档（`.docx` + `.pdf`）**：
  - **拒绝 AI 车轱辘话复读**：顶部只保留半页以内的**考前知识脉络**（层级树骨架），正文直奔图文核心考点、三线对比表、公式/代码块与克制的重点/易错提示框，文末附精炼自测题。
  - **双通道高保真渲染**：`python-docx` 原生生成可编辑 Word（中英双字体绑定、可点击回跳原片秒数的超链接、防断页控制）；独立 HTML5+CSS（内置离线 LaTeX 分式/上下标数学公式排版）驱动本地 Chromium/Edge/Chrome Headless 直出矢量 PDF（无浏览器时自动降级 Office COM 或 PyMuPDF 兜底）。
- **零额外 LLM API Key 门槛**：脚本专注流解析、远程抽帧与排版，多模态读图与知识提炼直接复用当前宿主 AI Agent。

---

## 成品排版实拍预览

以下为对 B站 47 分钟《高等数学》网课执行 **FFmpeg HTTP Range 秒级远程抽帧（总耗时 < 6 秒，零整片下载）** 后，直出的两页精编笔记实拍效果（同步生成可编辑 `.docx` 与矢量 `.pdf`）：

<p align="center">
  <img src="./docs/preview_page_01.png" width="48%" alt="NoteEasy Page 1 Preview" />
  <img src="./docs/preview_page_02.png" width="48%" alt="NoteEasy Page 2 Preview" />
</p>

---

## 工作流架构

```mermaid
flowchart LR
    A["在线视频链接 (B站 / YouTube / 慕课)"] --> B["probe_video.py 流解析 + 字幕/章节提取"]
    B -->|"有字幕/章节"| C["Agent 锁定核心考点时间戳"]
    B -->|"无字幕"| D["extract_frames.py --discover 稀疏探测翻页点"]
    C --> E["extract_frames.py FFmpeg HTTP Range 秒级抽帧 + dHash 去重"]
    D --> E
    E --> F["Agent 多模态读帧筛选 (半截板书可 +15s 秒级补抽)"]
    F --> G["高密度 note_payload.json (考前知识脉络 + 精讲 + 自测)"]
    G --> H["render_notes.py 双通道排版引擎"]
    H --> I["可编辑精美 Word (.docx)"]
    H --> J["印刷级矢量 PDF (.pdf)"]
```

---

## 快速安装

### 1. 克隆到你的 Agent Skills 目录

```bash
# Antigravity 全局 Skill 目录
git clone https://github.com/llldddyyy1119/noteeasy.git ~/.gemini/config/skills/noteeasy

# 或克隆到任意项目的 Workspace Skill 目录
git clone https://github.com/llldddyyy1119/noteeasy.git .agents/skills/noteeasy
```

### 2. 安装轻量 Python 依赖并自检

需要 **Python 3.10+**（无需手动安装配置系统 FFmpeg，`imageio-ffmpeg` 已自带静态二进制）：

```bash
pip install -r requirements.txt
python scripts/doctor.py
```

> Windows 终端推荐使用 `py -m pip install -r requirements.txt` 与 `py scripts/doctor.py`。

### 3. （可选）扫码解锁 B站 1080P 高清流与官方 AI 字幕

```bash
python scripts/auth_bilibili.py
```
使用手机哔哩哔哩 App 扫描生成的二维码图片一次，登录凭证仅安全保存在本机 `~/.noteeasy/cookies/bilibili.txt`（权限 `600`，不进版本库）。

---

## 使用方式

### 在 AI Agent 中直接对话使用（推荐）

直接把视频链接发给你的 Agent 即可，例如：

- `帮我用 noteeasy 把这节高数网课做成期末复习笔记（Word 和 PDF）：https://www.bilibili.com/video/BV1...`
- `用 noteeasy 提取这个 YouTube 算法教程的核心考点和板书截图，生成精简版笔记：https://www.youtube.com/watch?v=...`
- `把这节学校慕课做成考前知识脉络 + 重点图文笔记：<课程链接>`

### 命令行独立测试组件

1. **用内置示例一键验证 Word + PDF 双通道排版效果**：
   ```bash
   python scripts/render_notes.py --input examples/sample_note_payload.json --out-dir ./output --render-preview
   ```
2. **解析在线视频流与字幕**：
   ```bash
   python scripts/probe_video.py --url "https://www.youtube.com/watch?v=..." --out-dir ./.noteeasy_work/demo
   ```
3. **FFmpeg HTTP Range 远程秒级定点抽帧**：
   ```bash
   python scripts/extract_frames.py --probe-json ./.noteeasy_work/demo/probe.json --timestamps "01:20,04:45,09:10" --out-dir ./.noteeasy_work/demo
   ```

---

## 目录结构

```text
noteeasy/
├── SKILL.md                       # AI Agent 主控工作流指令
├── README.md                      # 项目说明文档
├── LICENSE                        # MIT 开源许可证
├── requirements.txt               # Python 依赖清单
├── scripts/
│   ├── common.py                  # 跨平台 FFmpeg/浏览器定位、防盗链头与回跳链接工具
│   ├── doctor.py                  # 环境与 PDF 渲染通道一键自检脚本
│   ├── auth_bilibili.py           # B站官方 Web 二维码扫码会话助手（解锁 1080P + AI 字幕）
│   ├── probe_video.py             # B站 / YouTube / 慕课流解析与字幕清洗提取器
│   ├── extract_frames.py          # FFmpeg HTTP Range / HLS 远程并发抽帧、dHash 去重与黑边裁切
│   └── render_notes.py            # 结构化 JSON -> 原生 .docx + 印刷级 .pdf 双通道渲染器
├── references/
│   ├── note-schema.md             # 笔记 JSON Schema 与反冗余高密度写作规范
│   └── platform-playbook.md       # 三大视频平台适配细节与排障手册
└── examples/
    └── sample_note_payload.json   # 算法课精编笔记示例数据
```

---

## License

MIT License © 2026 [llldddyyy1119](https://github.com/llldddyyy1119)
