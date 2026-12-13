# Lecture Desk · 课堂实录

面向大学生的 Windows 10/11 本地优先（Local-First）课堂录播整理、中文离线语音识别、可追溯 AI 笔记增强与本地知识库工具。

本项目独立开源运行，仅用于本人已获授权的课堂录播与复习资料，不抓包、不逆向校园内部接口、不下载受保护原始视频流。[反馈问题](https://github.com/Cyc-io/lecture-desk/issues) 时请先使用「设置与诊断」导出脱敏诊断包，切勿上传登录态、API Key 或真实课堂素材。

---

## 核心特性

- **离线高速解析优先 + 统一音视频导入与实时挂课兼容**：工作台提供「云课堂快速生成笔记（推荐）」「导入音视频（支持拖拽与批量导入 MP4 / MP3 / WAV / M4A / AAC / FLAC / OGG，纯音频自动跳过抽帧与 OCR，无 Key 纯本地离线可用）」「实时后台挂课」三大入口；支持「极速文字模式」、「完整图文模式」与「仅保存素材模式」。
- **自动章节划分与字幕/逐字稿多格式导出**：自动按 PPT、逐字稿与笔记划分可跳转可编辑课程章节；支持纯离线导出标准 SRT / WebVTT 字幕、纯文字 TXT、带时间戳 Markdown，以及统一 `$ / $$` 公式的 Obsidian 单课与整门课包。
- **自动还原课堂 PPT（「提取课件」，视频画面整理版）**：直接复用已提取的高清关键帧与 OCR（不重复解析视频），突破 8 张上限，支持去重、逐步动画完整页与板书批注保留、跨章节重现上下文、默认整帧去重（提供可选 PPT 区域自动识别与裁剪开关）、页面预览筛选与移除，以及**纯课件 PDF**（保持原始比例、长边 ≤ 1600px、JPEG 85 控体积）与**课件图片 + 对应课堂讲解 PDF**两种离线导出（仅含课堂真实出现内容，不由 AI 补全）。
- **上传原始参考课件辅助理解**：在「添加任务」或阅读/编辑页支持可选附加 PDF、PPTX、TXT、Markdown 原始课件（纯本地轻量解析，不依赖 Microsoft Office，不执行宏或外部链接）；支持跳页与重复讲解页码匹配（纯音频同样支持）、专业术语辅助语音纠错（**原始逐字稿与纠错结果分别保留**），置信度不足时自动降级为普通参考资料；内置 Prompt 注入隔离，默认仅发送相关匹配片段而非整份课件，并支持「仅本地匹配」零外发模式。
- **跨课次合并与期末复习总结**：在课程资料库支持多选同一门课程的多节已有课堂笔记一键「生成复习总结」（仅复用已有笔记与关联素材，不重下视频、不重跑 ASR/OCR，不引入向量库或 RAG 框架）；生成前展示预计调用次数、Token 与费用（未配价格时明确说明），自动输出 8 大复习模块、保留来源课次/时间/页码并区分老师强调与 AI 推测，支持新增课次增量缓存复用与无 Key 纯本地离线汇编，绝不覆盖原始课堂笔记。
- **体验打磨、诊断日志与存储空间管理**：常见异常（PyAV 解码失败、ASR 模型下载超时、API 401/429、端口占用、中文路径）均提供清晰中文引导；顶栏「更多」菜单支持「一键导出诊断日志」与「一键清理缓存」，长视频解析完成后自动清理可再生临时/中间缓存，并在设置中心提供 8 类空间统计与安全清理入口。
- **多机位智能识别、自定义处理区间与无损内容过滤**：支持多路视频的音频来源与 PPT 画面来源独立选择及时间偏移校正（不下载未选机位，不单凭分辨率或静音断言 PPT 机位）；支持单段/多段自定义处理区间（如 `00:10:00 - 00:35:00`）并完整保留原视频时间坐标；内置可选本地轻量级 VAD、黑屏与 ASR 重复过滤，不删除原视频、不误删正常停顿与静态 PPT，支持随时逐段查看与恢复。
- **本地视频联动阅读与多阶段智能缓存**：沉浸式阅读器内置可折叠本地视频播放器（基于已登记白名单 MP4 的 HTTP 206 Range 流式播放，禁止任意路径读取），支持倍速、断点记忆、点击逐字稿/笔记时间戳/PPT 跳转及实时联动高亮；原视频移动或删除后笔记仍正常使用，支持重新关联。内置 8 阶段缓存清单（文件指纹、音频、ASR、PPT、OCR、对齐、摘要、笔记），换模板/换模型/改 OCR 参数自动增量复用，重复导入自动提示。
- **统一任务队列、资源策略与独立存储管理**：支持批量加入离线任务、独立调节网络/CPU/AI 并发与节能/均衡/性能三种真实资源策略、暂停/恢复/取消/异常中断续传；独立存储管理页面分类展示 8 类占用与单课占用、自定义保存目录、任务前容量预估、安全清理临时与可再生缓存，手动导入原始视频受保护禁止自动删除，删除下载视频不连带删除笔记。
- **本地录制与防崩溃恢复（兼容模式）**：保留专用浏览器后台倍速挂课、桌面窗口/框选区域录屏、录制健康监控、15 秒原子断点续录、PCM WAV 修复、Windows 防自动休眠、磁盘空间预警与实验性多课独立音轨并行模式（`captureStream()`，上限 3 路）。
- **本地离线语音识别、本地 OCR 与可信模型管理**：基于 `sherpa-onnx` 与 [SenseVoice INT8 模型](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/main) 离线转写（单例复用免重复加载），Windows 下内置零额外依赖的 WinRT 本地 PPT OCR（如已安装 `rapidocr-onnxruntime` 则优先启用）。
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
  - 离线快速解析、按需 HTTP Range 音频读取、多机位对齐与稀疏 PPT 提取均基于本地合成短样本 MP4 与模拟 HTTP 服务完成验证，**尚未进行完整 90 分钟真实课程端到端下载与转写实测**（详见 [性能测试报告](docs/PERFORMANCE_REPORT.md) 与 [离线处理使用说明](docs/OFFLINE_PROCESSING_GUIDE.md)）。
  - Windows 本地 PPT OCR 默认调用系统内置 WinRT `OcrEngine`（需系统已安装对应语言包，如简体中文）；非 Windows 平台需另行安装 `rapidocr-onnxruntime` 或在「课件/OCR 补充文本」中手工粘贴。
  - 实验性多课独立音轨模式仅通过本地合成双标签页隔离验证，尚未在真实校园录播播放器中长期验证，默认关闭。

---

## 验证与源码打包

```powershell
# 1. 运行 Windows 一键启动离线集成测试（25 项）
start.bat --smoke

# 2. 运行全部单元测试、Phase 1/2 合成测试与离线解析测试
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v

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
