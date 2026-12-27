# 三大视频平台适配与排障手册（B站 / YouTube / 学校慕课）

## 1. B站网课（Bilibili）

### 1.1 分P视频与合集
- 用户发送形如 `https://www.bilibili.com/video/BV1xx...?p=5` 的链接时，`probe_video.py` 会自动解析 URL 中的 `p=5` 并只拉取第 5 P 的流与字幕，同时在生成的 Word / PDF 时间戳超链接中保留 `?p=5&t=255`，点击即可精准回跳至第 5 P 的对应秒数。
- 如需手动指定分P，传入 `--page <集数>`。

### 1.2 解锁 1080P 高清板书与 AI 字幕（`ai-zh`）
- **背景限制**：B站接口在未登录（无 `SESSDATA`）时，会将视频流限制在 360P/480P，且隐藏绝大多数网课依赖的官方 **AI 自动字幕（`ai-zh`）**。同时 Windows 版 Chrome/Edge 127+ 启用了 `v20` App-Bound Encryption，常规 `--cookies-from-browser` 会触发 DPAPI 解密锁报错。
- **标准扫码流程（仅需一次，长期有效）**：
  1. 生成官方登录二维码图片（非阻塞）：
     ```bash
     py "<SKILL_DIR>/scripts/auth_bilibili.py" --generate
     ```
  2. 将输出的 `qr_image`（默认 `~/.noteeasy/bilibili_qr.png`）展示给用户，请用户用手机哔哩哔哩 App 扫码确认。
  3. 轮询落盘会话：
     ```bash
     py "<SKILL_DIR>/scripts/auth_bilibili.py" --poll --timeout 120
     ```
  4. 成功后 Cookie 安全保存在用户本地 `~/.noteeasy/cookies/bilibili.txt`（权限 `600`，绝不写入项目仓库），后续 `probe_video.py` 访问 B站链接时会自动挂载。
- **免登录降级方案**：若用户不想扫码，`probe_video.py` 仍会正常提取公开视频流，随后在 `extract_frames.py` 中使用 `--discover` 模式通过 `dHash` 自动检测 PPT 翻页并抽帧。

### 1.3 防盗链 403 处理
- B站媒体 CDN 强制校验 `Referer: https://www.bilibili.com/` 与 `User-Agent`。`probe_video.py` 与 `extract_frames.py` 已默认注入完整 CRLF `-headers`，切勿手写裸 `ffmpeg -i <bilivideo_url>` 而不带 `-headers`。

---

## 2. YouTube 公开课与教程

- **编码优选**：YouTube 常见同时提供 `av01`（AV1）、`vp9` 与 `avc1`（H.264）。`probe_video.py` 已针对远程单帧 HTTP Range 解码做过排序，优先挑选 `1080p/720p` 的 **`avc1` 纯视频 DASH 流**，单帧截取出图耗时通常在 0.8~2 秒内。
- **自动字幕清洗**：YouTube 自动生成的 VTT 字幕存在双行滚动重复（上一句结尾会重复出现在下一句开头），`probe_video.py` 已优先选用 `json3` 轨道并内置前缀重叠去重器，可直接读取干净的 `transcript.txt`。
- **网络受限提示**：若本机访问 YouTube 超时，遵循系统环境变量 `HTTPS_PROXY` / `HTTP_PROXY`（`yt-dlp` 与 `ffmpeg` 均原生继承该代理环境变量）。

---

## 3. 学校慕课（中国大学MOOC / 学堂在线 / 超星学习通 / 校内录播）

高校慕课常见两类技术形态：

### 3.1 公开静态或标准录播页
- `probe_video.py` 会依次尝试 `yt-dlp` → 静态 HTML 媒体标签嗅探 → 本机 Headless Chromium DOM 渲染嗅探，自动提取 `.m3u8` 或 `.mp4` 流地址。
- 对于 HLS `.m3u8` 分片流，`extract_frames.py` 使用前置 `-ss <timestamp> -i <m3u8_url> -frames:v 1`，FFmpeg 会根据 `m3u8` 索引直接计算并**仅下载目标时间戳所在的单个 `.ts` 分片**（通常仅 2~5 秒、几百 KB），同样无需下载完整课程视频。

### 3.2 动态 SPA 播放器或需校园网登录课程（三级联动法）
当 `probe_video.py` 返回 `DYNAMIC_SPA_STREAM_NEEDS_BROWSER`（常见于中国大学MOOC `icourse163.org`、学堂在线 `xuetangx.com`、超星 `chaoxing.com`、智慧树等异步签名播放器）：
1. 调用宿主 Agent 的 **Browser 工具** 打开用户提供的课程页面。
2. 若页面跳转至登录页/校园统一身份认证页：**暂停并提示用户在浏览器面板中自行登录**（严禁索要或代填账号密码、严禁绕过验证码）。
3. 视频开始播放或加载出播放器后，在页面上下文读取真实媒体流地址：
   - 优先检查 `document.querySelector('video')?.currentSrc`（若为 `http(s)://...mp4`）；
   - 若 `currentSrc` 为 `blob:`（MSE 播放 HLS），从 `performance.getEntriesByType('resource').map(r => r.name).filter(u => /\.(m3u8|mp4)(\?|$)/i.test(u))` 提取真实的 `.m3u8` / `.mp4` URL。
4. 将提取到的流地址传入 `probe_video.py` 与 `extract_frames.py`：
   ```bash
   py "<SKILL_DIR>/scripts/probe_video.py" --url "<原始课程页URL>" --stream-url "<提取到的m3u8或mp4地址>" --referer "<原始课程页URL>" --title "<课程章节名>" --out-dir "<WORK_DIR>"
   py "<SKILL_DIR>/scripts/extract_frames.py" --probe-json "<WORK_DIR>/probe.json" --discover --out-dir "<WORK_DIR>"
   ```

### 3.3 DRM 加密流边界
- 若课程流包含 `#EXT-X-KEY:METHOD=SAMPLE-AES` 或 Widevine / FairPlay 商业硬件 DRM，`probe_video.py` 会返回 `DRM_PROTECTED`（退出码 `3`）。此时应诚实告知用户该课程启用了平台加密保护，不支持直接流抽帧。
