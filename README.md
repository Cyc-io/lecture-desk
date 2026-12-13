# Lecture Desk · 课堂实录

面向大学生的 Windows 10/11 本地优先（Local-First）课堂录播整理、中文离线语音识别、可追溯 AI 笔记增强与本地知识库工具。

本项目独立开源运行，仅用于本人已获授权的课堂录播与复习资料，不抓包、不逆向校园内部接口、不下载受保护原始视频流。[反馈问题](https://github.com/Cyc-io/lecture-desk/issues) 时请先使用「设置与诊断」导出脱敏诊断包，切勿上传登录态、API Key 或真实课堂素材。

---

## 核心特性

- **本地录制与防崩溃恢复**：支持专用浏览器后台倍速挂课（自动跟踪有声主视频与双时间轴记录）、桌面窗口/框选区域录屏、本地/已授权公网 MP4 导入；内置录制健康监控（卡顿/缓冲/黑屏/静音/登录失效检测）、15 秒原子断点续录、PCM WAV 自动修复、Windows 防自动休眠（`PowerRequestSystemRequired`）、磁盘空间预警停录与 Windows/网页通知。
- **多课程任务中心与零串音保护**：统一管理活跃录制、AI 生成队列、断点恢复与模型下载任务。默认采用单课稳定模式（WASAPI 系统环回）；提供显式开启的**实验性多课独立音轨并行模式**（`captureStream()`，上限 3 路，严格隔离且不支持时失败关闭，绝不静默退回系统混音）。
- **本地离线语音识别与可信模型管理**：基于 `sherpa-onnx` 与 [SenseVoice INT8 模型](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/main) 在 CPU 离线转写中文，音频始终留在本机。内置断点续传、暂停/恢复/取消、可信源白名单、SHA-256 完整性校验与离线模型文件导入。
- **可追溯 AI 笔记增强**：内置 6 套笔记模板（标准、详细精讲、考前速记、康奈尔、药学专业、数理推导）并支持自定义模板管理；长课自动分段与有界分层合并（保留课程尾部内容）、失败分段独立重试、实时取消、明确区分「老师明确强调 / 老师明确排除 / AI 推测重点 / 待核对」、来源引用校验与单课 Token/费用核算。
- **本地课程资料库、版本历史与多格式离线导出**：基于 SQLite WAL + FTS5 trigram 的连续中文全文搜索（支持笔记、逐字稿、课件/OCR、课程、教师、标签、时间范围筛选）；分屏 Markdown + KaTeX 公式编辑、乐观锁冲突保护（防覆盖手动编辑）、历史版本预览与无损恢复、回收站软删除与二次确认彻底删除；离线导出 **Markdown / Obsidian ZIP**（单课与整门课合集）、**Word (.docx，含原生 OMML 公式)**、**A4 PDF**（本机无头 Edge/Chrome 隔离打印）与**独立离线 HTML**。
- **安全与隐私优先**：服务仅监听 `127.0.0.1` 并严格校验 `Host`/`Origin`/`X-Lecture` 与 CSP；API Key 在 Windows 上由当前用户 **DPAPI** 加密保存（更换 Base URL 时 fail-closed 不复用旧密钥，支持旧版明文配置显式一键迁移）；结构化 JSONL 脱敏日志与固定白名单脱敏诊断 ZIP 导出。

---

## 快速开始（Windows 10/11）

1. 安装 **64 位 Python 3.12**（含 `py` 启动器与 Tk）与 **Node.js 24**（含 `npm`），以及 Microsoft Edge 或 Google Chrome。
2. 双击运行 `start.bat`（或 `start.cmd`）：
   - 首次启动会自动创建 `.venv`、安装 `requirements.txt` 依赖，并执行 `npm ci` 准备本地离线 KaTeX 与 markdown-it 资源。
   - 启动完成后自动在浏览器打开 `http://127.0.0.1:<随机端口>` 控制台。
3. 跟随首次使用引导（或在「设置与诊断」中）完成：
   - 本机运行环境体检；
   - 配置 OpenAI 兼容对话服务（Base URL、API Key、模型 ID）并测试连通性；
   - 预下载或离线导入 SenseVoice INT8 本地语音模型（约 239 MB）。
4. 在「工作台」或「录制与任务中心」打开专用浏览器（登录态保存在 `data/browser_profile/`）点开授权录播课后启动挂课，或导入本地 MP4。按 `F9` 可随时打点。
5. 退出前请先停止所有录制任务，再在命令行窗口按 `Ctrl+C` 安全结束服务。

---

## 安全与数据边界

- **本地数据目录**：所有用户数据位于 `data/`（配置 `config.json`、课程资料 `notes/`、索引 `.lecture-library.sqlite3`、模型 `models/`、专用浏览器资料 `browser_profile/`、日志 `logs/`、导出 `exports/`），已被 `.gitignore` 与 `pack.py` 严格排除，**请勿共享 `data/` 目录**。
- **API Key 保护**：Windows 环境下新保存或迁移后的密钥以 DPAPI 当前用户密文（`apiKeyEncrypted` + `apiKeyEndpoint`）保存，不再写入明文 `apiKey`。
- **数据发送确认**：仅在您主动触发或明确勾选自动生成时，才将逐字稿、打点、课件文字（及可选开启视觉时的最多 8 张压缩关键帧）发送至您配置的模型地址；音频始终留在本机。
- **当前限制说明**：
  - 本地自动截图 OCR 引擎尚未实现，目前可通过「课件/OCR 补充文本」录入讲义，或开启视觉模型识图补充板书公式。
  - 实验性多课独立音轨模式仅通过本地合成双标签页隔离验证，尚未在真实校园录播播放器中长期验证，默认关闭。

---

## 验证与源码打包

```powershell
# 1. 运行 Windows 一键启动离线集成测试（25 项）
start.bat --smoke

# 2. 运行全部单元测试与端到端集成测试
.\.venv\Scripts\python.exe -X utf8 -m unittest -v tests.test_integration tests.library.test_library tests.exporters.test_exporters
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/security -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/downloads -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/diagnostics -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/intelligence -v

# 3. 验证实验性播放器音频隔离（仅使用本地合成音轨）
.\.venv\Scripts\python.exe -X utf8 audio_isolation_smoke.py

# 4. 语法与依赖检查
.\.venv\Scripts\python.exe -m compileall -q replay_companion tests
node --check web/app.js
node --check replay_companion/player_audio.js
.\.venv\Scripts\python.exe -m pip check

# 5. 生成源码白名单发行压缩包（dist/lecture-desk-source.zip，不含 data/.venv/node_modules/Git 历史）
.\.venv\Scripts\python.exe -X utf8 pack.py
```

---

## 许可

本项目源码采用 **AGPL-3.0-or-later**，详见 [LICENSE](LICENSE)。第三方运行与前端依赖保留各自上游许可（包括 `httpx` BSD-3-Clause、`mss`/`markdown-it`/`KaTeX`/`python-docx` MIT、`Pillow` MIT-CMU、`NumPy` BSD、`OpenCV`/`PyAudioWPatch`/`sherpa-onnx` Apache-2.0、`av` BSD、`websockets` BSD 等）。发布二进制或再分发第三方资源前，请按实际安装版本核对对应许可证与源码义务。
