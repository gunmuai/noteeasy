# NoteEasy (`noteeasy`)

> **不下载整部视频 · FFmpeg HTTP Range 秒级远程抽帧 · 反冗余高密度排版 · 一键同步产出精美 Word (`.docx`) 与印刷级 PDF (`.pdf`) 学习笔记**

**NoteEasy** 是一个专为 **期末突击大学生、不想手抄板书的学习者、以及没时间刷完冗长网课却希望直接靠笔记掌握核心知识的人群** 打造的 AI Agent Skill（原生适配 Antigravity、Claude Code、Cursor 等支持 `SKILL.md` 的智能体环境）。

只需把一条 **B站网课、YouTube 教程、或大学慕课（MOOC）** 链接发给 AI，NoteEasy 即可在不下载几百 MB 完整视频的前提下，精准定位核心考点时间戳，通过 **FFmpeg HTTP Range / HLS 单分片寻址** 远程拉取极小数据块截取 1080P 高清板书/PPT 画面，经感知哈希（dHash）去重与多模态看图提炼后，同步生成**原生可编辑的 `.docx`** 与**教材印刷级 `.pdf`**。

---

## 核心亮点

- **真正的 FFmpeg HTTP Range 远程秒级抽帧**：前置 `-ss` + `-seekable 1` + 防盗链请求头直连媒体流，单张 1080P 关键帧仅拉取约 **200~600 KB** 数据（HLS `.m3u8` 慕课流仅拉取目标秒数所在的单个 `.ts` 分片），告别漫长的整片下载与磁盘占用。
- **分阶段视频级缓存、零 Token 质检与高可控交互（v1.3）**：
  - **智能断点续跑**：以 `平台_视频ID_分P`（含可选片段区间）为键自动缓存 `probe.json`、`transcript.txt`、时间戳命名帧与 OCR 结果；遇到 B站/YouTube 签名流链接过期时仅刷新流地址而保留已缓存字幕/ASR，长课中断重跑零浪费；
  - **上下文/Token 消耗直降 75%**：`prepare_video.py` 一键完成探流、抽帧与带编号九宫格拼图（`contact_sheet.jpg`），长课自动生成带行号索引的 `transcript_digest.md`，渲染验收合并输出 `preview_sheet.png`——整节 1 小时网课仅需 **4~5 次工具调用**即可走完全程；
  - **零 Token 确定性质量校验（`validate_notes.py`）**：渲染前自动校验 LaTeX 花括号与 `$` 闭合、插图文件存在性、防误插缩略拼图、并对照字幕/帧清单发出时间错位与大段遗漏提醒（支持 `--strict` 严控模式）；
  - **片段切片、实时进度与默认输出目录**：全链路支持 `--range 10:00-25:00` 仅处理课程片段；抽帧过程向 `stderr` 实时输出进度百分比与 ETA（不破坏 `stdout` JSON）；支持通过 `NOTEEASY_OUTPUT_DIR` 或 `noteeasy.local.json` 全局配置默认输出目录，无需每次手写 `--out-dir`。
- **三大主流学习场景全覆盖**：
  - **B站网课（Bilibili）**：支持单集、分P（`?p=N`）、合集，内置 `auth_bilibili.py` 官方二维码扫码会话缓存（突破 Windows 新版浏览器 Cookie `v20` 加密锁，一键解锁 **1080P 高清板书 + 官方 AI 字幕 `ai-zh`**），同时支持免登录访客降级运行。
  - **YouTube 课程**：自动优选 `avc1`（H.264）流加速单帧解码，提取章节（Chapters）并清洗自动滚动字幕重叠行。
  - **学校慕课（MOOC）**：支持 `.m3u8` / `.mp4` 直连与网页媒体流嗅探，配合宿主 Agent 浏览器工具可无缝衔接中国大学MOOC、学堂在线、超星及校内统一认证录播页。
- **智能画面清洗、防讲师遮挡与无字幕双保险**：
  - **单连接微距连拍防遮挡（`--smart-burst`）**：针对定点时间戳自动在同一次 HTTP Range 连接内连采 3 秒微距候选帧，按边缘锐度选出老师未挡黑板、板书动画最完整的最佳帧；
  - 64 位 **dHash 感知哈希去重**（同一页板书多次停留时自动保留书写更完整的一帧）+ 自动剔除黑屏转场 + **黑边自动裁切（Letterbox Auto-Crop）**；
  - **无字幕双兜底**：既支持 `--discover` 稀疏探测翻页点，也内置 `transcribe_helper.py`（`--auto-asr`）仅拉取极小低码率音频流进行远程语音转写（支持 SiliconFlow 免费 `SenseVoiceSmall` / Whisper API / 本地离线 `faster-whisper`），纯口播无板书课也不漏重点。
- **克制、高密度、零废话的多格式文档（`.docx` + `.pdf` + 可选 `.md`）**：
  - **拒绝 AI 车轱辘话复读**：顶部只保留半页以内的**考前知识脉络**（层级树骨架），正文直奔图文核心考点、三线对比表、公式/代码块与克制的重点/易错提示框，文末附精炼自测题。
  - **细节拉满的双通道渲染**：`python-docx` 原生生成可编辑 Word（中英双字体、**公式原生真上下标**、可点击回跳原片秒数的超链接）；独立 HTML5+CSS 驱动本地 Chromium Headless 直出矢量 PDF，并自动注入 **PDF 侧边栏章节书签大纲（GoodNotes / 平板阅读器一键跳章节）+ 页脚页码**；支持 `--with-md` 同步导出 Obsidian / Notion 友好 Markdown。
- **全生态主流大模型与全客户端通吃**：
  - **多模态与纯文本模型双兼容**：不仅支持 Gemini、Claude、GPT-4o、智谱 `GLM-4V`、通义 `Qwen2.5-VL`、豆包视觉版、Kimi 多模态直接看图，还专为 **`DeepSeek-V3 / DeepSeek-R1`** 等纯文本模型内置了 **RapidOCR 本地离线识图兜底** 与 **“轻量视觉模型 + DeepSeek”双模型协同**；
  - **四种接入方式**：① 标准 `SKILL.md`（Antigravity / Claude Code / Cursor / Cline / Roo Code / Trae）；② **DeepSeek Harness (DSH / `dsh-market`) 原生插件**（零 npm 编译依赖，直接注册 `noteeasy_prepare_video` / `noteeasy_inspect` / `noteeasy_render_notes` 三个工具）；③ 标准 **`mcp_server.py`**（Cherry Studio / Chatbox / Dify / Claude Desktop 等任意 MCP 客户端）；④ 独立 **`auto_note.py` CLI**（直连国内外主流模型 API 一条命令成稿）。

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

## 支持的主流大模型与客户端生态

NoteEasy 同时支持 **原生多模态大模型（直接读帧）** 与 **纯文本推理大模型（通过内置离线 RapidOCR 或双模型协同读帧）**：

### 1. 原生多模态模型（有字幕 / 无字幕纯板书网课开箱满血支持 ✅）

| 厂商 / 生态 | 支持的主流模型 | 场景优势 |
| :--- | :--- | :--- |
| **Google Gemini** | `Gemini 2.5 Pro / Flash`、`Gemini 3 / 4` 系列 | 多模态读图与手写板书微积分公式识别极强 |
| **Anthropic Claude** | `Claude 3.5 / 3.7 Sonnet`、`Claude 4 / 4.5 / 4.6 (Sonnet / Opus)` | 结构化逻辑梳理、代码课与长文档排版极稳 |
| **OpenAI** | `GPT-4o`、`GPT-4.1`、`GPT-5` 系列、`o3 / o4-mini` | 综合图文理解与公式还原均衡 |
| **智谱 GLM（视觉版）** | `GLM-4V-Plus`、`GLM-4V-Flash`（官方免费接口）、`GLM-4.5V` | 国内直连高速，中文 PPT 与板书识别准确 |
| **阿里通义千问（VL）** | `Qwen2.5-VL (72B / 32B / 7B)`、`Qwen-VL-Max / Plus`、`Qwen3` 多模态版 | 中文课件、表格与复杂数学公式 OCR 拔尖 |
| **字节豆包（视觉版）** | `Doubao-1.5-vision-pro`、`Doubao-Seed-1.6`（多模态版） | 国内高并发低延迟，中文网课理解自然 |
| **月之暗面 Kimi** | `Kimi K2.5`、`moonshot-v1-vision-preview` | 长上下文优势明显，适合 1~2 小时大课 |
| **其他多模态模型** | 腾讯 `Hunyuan-Vision`、阶跃星辰 `Step-1V / 2V`、xAI `Grok` 视觉版、`Llama-3.2-Vision` | 均支持直接读取 1080P 关键帧图片 |

### 2. 纯文本主力推理/编程模型（自动启用离线 RapidOCR 或双模型协同 ⚡）

| 厂商 / 生态 | 支持的主流模型 | 协同工作机制 |
| :--- | :--- | :--- |
| **DeepSeek** | `DeepSeek-V3 (deepseek-chat)`、`DeepSeek-R1 (deepseek-reasoner)` | 自动通过内置离线 `RapidOCR` 提取每张 PPT/板书文字写入 `ocr_text`；或搭配免费 `GLM-4V-Flash` 识图后再交由 DeepSeek 深度提炼 |
| **智谱 GLM（纯文本）** | `GLM-4-Plus / Air / Flash`、`GLM-4.5 / 4.7`（Coding Plan） | 同上，支持本地 OCR 或同账号 `GLM-4V-Flash` 视觉辅助 |
| **通义千问（纯文本）** | `Qwen-Max / Plus`、`Qwen2.5-Coder`、`QwQ-32B` | 同上，支持本地 OCR 或 `Qwen-VL` 视觉辅助 |
| **硅基流动 / 其他** | `SiliconFlow` 全系模型、`Doubao-pro`、`Moonshot-v1`、`Llama-3.3-70B` | 兼容所有 OpenAI 格式接口 |

---

## 快速安装

### 1. 克隆到你的 Agent Skills 目录

```bash
# Antigravity 全局 Skill 目录
git clone https://github.com/gunmuai/noteeasy.git ~/.gemini/config/skills/noteeasy

# 或克隆到任意项目的 Workspace Skill 目录
git clone https://github.com/gunmuai/noteeasy.git .agents/skills/noteeasy
```

### 2. 安装轻量 Python 依赖并自检

需要 **Python 3.10+**（无需手动安装配置系统 FFmpeg，`imageio-ffmpeg` 已自带静态二进制）：

```bash
# 基础核心依赖
pip install -r requirements.txt

# （可选）通过 PEP 621 extras 按需安装本地离线语音转写 ASR（faster-whisper）
pip install -e ".[asr]"
# 或直接：pip install -r requirements-asr.txt

# 环境诊断（自动检测 FFmpeg、PDF、OCR 与 ASR，并输出可直接复制的安装与兼容命令）
python scripts/doctor.py

# 一键安装到全局 Agent Skills 目录并输出当前机器的 MCP 配置 JSON
python scripts/install_skill.py --target antigravity --print-mcp
```

> **关于本地 ASR（`faster-whisper` / `ctranslate2`）的跨版本兼容**：现代 `ctranslate2 >= 4.9` 已提供 Python 3.10–3.14 Windows/Linux 预编译 wheel；若在特殊系统或更老/更新架构下缺少 wheel，可建立独立 Python 3.12 虚拟环境并通过环境变量 `NOTEEASY_ASR_PYTHON`（或在 `noteeasy.local.json` 中配置 `"asr_python"`）挂载，也可零安装直接配置 `SILICONFLOW_API_KEY` 使用免费的 `FunAudioLLM/SenseVoiceSmall` 云端转写。

> Windows 终端推荐使用 `py -m pip install -r requirements.txt` 与 `py scripts/doctor.py`。

### 3. （可选）扫码解锁 B站 1080P 高清流与官方 AI 字幕

```bash
python scripts/auth_bilibili.py
```
使用手机哔哩哔哩 App 扫描生成的二维码图片一次，登录凭证仅安全保存在本机 `~/.noteeasy/cookies/bilibili.txt`（权限 `600`，不进版本库）。

---

## 使用方式

### 在 AI Agent 中直接对话使用（推荐）

安装好 Skill 后，直接在对话框发送**「触发词 + 视频链接」**即可全自动生成 `.docx` 与 `.pdf` 双格式笔记：

- **最简推荐发法**：
  - `帮我做成笔记：https://www.bilibili.com/video/BV1...`
  - `noteeasy https://www.youtube.com/watch?v=...`
- **顺手附加个性化要求**：
  - `做成期末复习笔记：<视频链接>`
  - `只把 10:00-25:00 这一段做成图文笔记：<视频链接>`
  - `做成极简版笔记，不要自测题：<视频链接>`
  - `帮我把这节学校慕课的第 3 集做成重点图文笔记：<课程链接>`

> **💡 为什么建议顺手带上“做笔记 / 期末复习 / noteeasy”？**
> 如果只发送一条光秃秃的网址、没有任何文字说明，AI 可能会先追问你“是要在浏览器中打开它，还是要总结网页？”。只要附带 **“做笔记”、“期末复习”** 或 **`noteeasy`** 任意一个词，Agent 就会 100% 自动唤醒本 Skill，一口气跑完 **探流 → HTTP Range 秒级抽帧 → 读图提炼 → 同步输出 `.docx` + `.pdf`**。

### 在 DeepSeek Harness (DSH) / `dsh-market` 中作为原生插件安装

支持在 DeepSeek Harness（`dsh web` 或 DSH 桌面端）直接安装，零 npm 构建依赖，自动向 DSH 注册 `noteeasy_prepare_video`、`noteeasy_inspect`、`noteeasy_render_notes` 三个低 Token 工具（默认开启离线 RapidOCR，DeepSeek 纯文本模型也能直接读懂 PPT 与板书）：

```bash
# 通过 GitHub Release 预构建包秒装（推荐，免构建授权）
dsh plugin --profile web add https://github.com/gunmuai/noteeasy/releases/download/v1.3.1/noteeasy-1.3.1.tgz

# 或直接从 GitHub 仓库安装
dsh plugin --profile web add github:gunmuai/noteeasy
```
> 首次使用请确保本机已安装 Python 3.10+ 与核心依赖（`pip install -r requirements.txt`），也可在 DSH 对话中直接调用 `noteeasy_inspect(action="doctor")` 自检环境。

### 在 Cherry Studio / Chatbox / Cline / Cursor 中作为 MCP 服务使用（适配 DeepSeek & GLM）

任何支持 **MCP（Model Context Protocol）** 的桌面客户端，只需在 `mcpServers` 配置中添加：

```json
{
  "mcpServers": {
    "noteeasy": {
      "command": "python",
      "args": ["/你的路径/noteeasy/scripts/mcp_server.py"]
    }
  }
}
```
> Windows 用户可将 `"command"` 填为 `"py"`。`mcp_server.py` 默认开启 `enable_ocr=true`，即使客户端当前挂载的是纯文本 `DeepSeek-V3 / R1`，也能自动收到每张关键帧的板书/PPT 识别文本并完成图文排版！

### 独立命令行一键成稿（直连 DeepSeek / 智谱 GLM / 通义千问 / 豆包 / Kimi API）

脱离 AI 客户端，也可直接通过 `scripts/auto_note.py` 一条命令从视频 URL 生成 `.docx` + `.pdf`：

```bash
# 1. 纯文本 DeepSeek-V3 + 本地离线 RapidOCR 识图
export DEEPSEEK_API_KEY="sk-..."
python scripts/auto_note.py --url "https://www.bilibili.com/video/BV1..." --provider deepseek --out-dir ./output

# 2. 黄金性价比双模型组合：智谱免费 GLM-4V-Flash 看板书公式 + DeepSeek-R1 写高密度笔记
export DEEPSEEK_API_KEY="sk-..."
export ZHIPU_API_KEY="..."
python scripts/auto_note.py --url "https://www.bilibili.com/video/BV1..." --provider deepseek --model deepseek-reasoner --vision-provider glm --out-dir ./output

# 3. 智谱 GLM-4V / 通义千问 Qwen-VL 单模型多模态直出
export ZHIPU_API_KEY="..."
python scripts/auto_note.py --url "https://www.youtube.com/watch?v=..." --provider glm --model glm-4v-plus --out-dir ./output
```

### 命令行分步调试组件

1. **用内置示例一键验证质量校验与 Word + PDF 双通道排版效果**：
   ```bash
   python scripts/render_notes.py --input examples/sample_note_payload.json --render-preview
   ```
2. **一键探流 + 片段抽帧 + 拼图（支持 `--range` 与实时进度）**：
   ```bash
   python scripts/prepare_video.py --url "https://www.youtube.com/watch?v=..." --range "10:00-25:00"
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
├── package.json                   # DeepSeek Harness (DSH) 原生插件清单（含 dsh.bundle）
├── cordis.patch.yml               # DSH Cordis 插件挂载配置
├── screenshots.json               # dsh-market 市场详情页轮播实拍图配置
├── pyproject.toml                 # PEP 621 打包与可选 extras（[ocr] / [asr] / [dev] / [all]）
├── requirements.txt               # Python 核心依赖清单
├── requirements-asr.txt           # 可选本地离线 ASR 依赖（faster-whisper）
├── requirements-dev.txt           # 开发与 CI 回归测试依赖（pytest）
├── .github/workflows/ci.yml       # GitHub Actions 自动化 CI（Python 3.11/3.12 pytest + Node.js DSH 插件自检）
├── assets/
│   └── icon.png                   # dsh-market 插件市场方形卡片图标（256x256 PNG）
├── dsh/
│   └── index.js                   # DSH 原生 Cordis 插件桥接入口（零依赖纯 ESM）
├── scripts/
│   ├── common.py                  # 跨平台 FFmpeg/浏览器定位、视频级缓存键、CDN TTL 检测与本地路径配置
│   ├── doctor.py                  # 环境、PDF、OCR 与 ASR（含一键安装命令与兼容指引）自检脚本
│   ├── prepare_video.py           # 一键断点续跑准备脚本（探流 + 抽帧缓存 + 拼图 + 字幕速览）
│   ├── auth_bilibili.py           # B站官方 Web 二维码扫码会话助手（解锁 1080P + AI 字幕）
│   ├── probe_video.py             # B站 / YouTube / 慕课流解析与字幕清洗提取器
│   ├── extract_frames.py          # FFmpeg HTTP Range / HLS 远程并发抽帧、防遮挡微距择优、dHash 去重与 --ocr
│   ├── ocr_helper.py              # 三级关键帧识字引擎（可选视觉 VLM -> 离线 RapidOCR -> 系统原生 OCR）
│   ├── transcribe_helper.py       # 远程极小音频流语音转写兜底（SenseVoice / Whisper / 本地 faster-whisper）
│   ├── validate_notes.py          # 零 Token 确定性质量校验（LaTeX 语法、防误插拼图、帧对齐与覆盖率提醒）
│   ├── render_notes.py            # 结构化 JSON -> 原生 .docx (真上下标) + .pdf (带书签大纲) + 可选 .md
│   ├── mcp_server.py              # 零依赖标准 MCP Server（含分P列表与长字幕分页读取工具）
│   ├── auto_note.py               # 独立一键成稿 CLI（预置 DeepSeek / GLM / 千问 / 豆包 / Kimi / OpenAI / Gemini）
│   └── install_skill.py           # 跨平台全局 Skill 一键安装与 MCP 配置生成器
├── references/
│   ├── note-schema.md             # 笔记 JSON Schema 与反冗余高密度写作规范
│   └── platform-playbook.md       # 三大视频平台适配细节与排障手册
├── examples/
│   └── sample_note_payload.json   # 算法课精编笔记示例数据
└── tests/
    ├── test_core.py               # 核心模块与 DSH 清单单元测试套件
    ├── test_dsh_plugin.mjs        # DSH Cordis 原生插件 Node.js 自动化端到端自检
    └── test_e2e_local_video.py    # 合成小 MP4 全链路端到端测试与耗时/上下文基准统计
```

---

## License

MIT License © 2026 [gunmuai](https://github.com/gunmuai)
