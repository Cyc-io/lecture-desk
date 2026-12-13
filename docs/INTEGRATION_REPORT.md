# Lecture Desk 统一集成报告

- **集成工作树**：`C:\Users\cyc\Desktop\lecture-desk-integration`
- **集成分支**：`codex/lecture-integration`（基于 `codex/preview@a272d8a`）
- **原始分支与工作树状态**：全部完整保留，未执行任何覆盖、改写或推送。
- **应用版本**：`1.0.0-rc1`

---

## 一、原始五分支交付核实与合并结果

| 分支 | 原始提交 | 实际交付核实 | 合并冲突与解决结果 |
| :--- | :--- | :--- | :--- |
| `codex/preview` | `a272d8a` | 单课浏览器 CDP + WASAPI 录课、桌面窗口/框选录屏、MP4/直链导入、SenseVoice 本地转写、P0 实验性 `player_audio.js` 与 `audio_isolation_smoke.py`、`CDPClient.player(..., probe=False)` + `self.selected` | 作为集成基线；**核实发现未实现本地 OCR 引擎、多课程调度器与双时间轴映射** |
| `codex/recording-reliability` | `7148541` | `health.py`, `recovery.py`, `power.py`, `storage_monitor.py`, `notifications.py` 与引擎/HTTP/测试接入 | 仅 `replay_companion/browser.py` 存在 1 处签名冲突：合并为 `player(self, speed, probe=False, *, resume_time=None)` 并保留 `self.selected`、`probe` 与 `resume_time`；`pack.py` 与 `README.md` 自动合并后统一更新 |
| `codex/lecture-security` | `36ac972` | `security/api_keys.py`（DPAPI）、`security/logging.py`（脱敏 JSONL）、`downloads/model_downloader.py`（续传+SHA-256）、`diagnostics/environment.py`、`diagnostics/report.py`（脱敏诊断 ZIP） | 无冲突合入，并全面接入 `provider.py`、`asr.py`、`engine.py`、`__main__.py` 与设置中心 |
| `codex/lecture-intelligence` | `f561aac` | `intelligence/`（数据模型、6 套内置+自定义模板、分段与有界分层合并、来源引用校验、重点/排除分离、费用统计、取消/单分段重试） | 无冲突合入，并全面接入 `engine.py`、`tasks.py`、`__main__.py` 与前端阅读器/任务中心 |
| `codex/lecture-library` | `755db01` | `library/core.py`（SQLite WAL + FTS5 trigram、乐观锁 revision、版本历史、回收站）、`exporters/`（Markdown/Obsidian、Word DOCX+OMML、离线 A4 PDF） | 无冲突合入，依赖合并至 `requirements.txt`，移除冗余 `requirements-library.txt`，并全面接入后端与 UI |

---

## 二、全面代码审查发现与修复清单

| 编号 | 类别 | 发现的问题 | 修复措施 |
| :--- | :--- | :--- | :--- |
| 1 | 并发与阻塞 | `NotificationManager.emit()` 在 `Engine.lock` 内同步执行 `subprocess.run(powershell.exe, timeout=4)`，会阻塞 `/api/status` 与心跳 | 将所有通知收集在锁内、在释放 `Engine.lock` 之后统一派发（`engine.py`、`tasks.py`） |
| 2 | 竞态条件 | `Engine.stop()` 在释放锁后异步触发 `library.scan()`，导致 Windows 下并发停录/测试退出时 `.lecture-library.sqlite3` 句柄争用 | `Engine.library` 改为按需惰性初始化；在 `stop()` 内受控同步增量扫描（仅在已初始化库实例时执行） |
| 3 | Windows 端口安全 | Python `ThreadingHTTPServer` 默认开启 `SO_REUSEADDR`，在 Windows 上允许两个进程绑定同一 `127.0.0.1:PORT` 引发端口劫持/静默路由到旧进程 | 在 `LectureServer` 中禁用 `allow_reuse_address` 并显式启用 `SO_EXCLUSIVEADDRUSE` |
| 4 | 历史配置迁移 Bug | 首次合并时将 `{**DEFAULTS, **raw_old}` 传入 `configure()`，导致旧版 `textModel` 被 `DEFAULTS["model"]` 覆盖 | 修复为直接传 `configure(DEFAULTS, raw_old)`，保证旧版 `textModel` 正确迁移且 `asrApiKey`/`vlApiKey` 移除、旧明文 `apiKey` 保留直至显式 DPAPI 迁移 |
| 5 | 密钥泄露与安全 | 主程序原将 `apiKey` 明文写入 `config.json` 且常驻内存配置对象 | 全面接入 `ApiKeyStore`（Windows 当前用户 DPAPI 加密为 `apiKeyEncrypted` + `apiKeyEndpoint`），更换 Base URL 严格 fail-closed 清除旧密钥；请求时按需内存解密，提供 `/api/key-migrate` 显式迁移 |
| 6 | 文件排他写碰撞 | `Capture.sample`/`audio` 按毫秒排他创建（`xb`），同毫秒连续写入会触发 `FileExistsError` 中断录制 | 抽离 `open_exclusive_media()` 碰撞时递增毫秒号，同时保留排他写语义与断点偏移下界 `max(self.elapsed_offset, ...)` |
| 7 | 健康监控状态对齐 | `engine._watch` 磁盘临界时写入 `error_kind = "disk"`，而 `health.py` 识别 `"disk_critical"` | 统一修正为 `"disk_critical"` |
| 8 | 环境诊断异常 | `EnvironmentDoctor` 在 `data_dir` 尚未创建时直接对其调用 `shutil.disk_usage()` 抛 `FileNotFoundError`；依赖列表缺少 `python-docx` 与 `Pillow` | 增加向上查找最近存在目录的逻辑，补全 `docx`/`PIL` 检查，并在源码模式新增 KaTeX/markdown-it 离线资源检查 |
| 9 | 模型下载与清理兼容 | `asr.py` 原自写简单下载循环，无暂停/续传/锁保护；`storage_monitor.py` 未忽略 `.lock` 锁文件且未识别 `.part.json` | `asr.py` 迁移至 `ModelDownloader`（配置 HuggingFace/hf-mirror 官方可信主机与 SHA-256、缓存复用、暂停/取消、离线导入）；`storage_monitor.py` 跳过 `.lock` 并清理 `.part.json` |
| 10 | 多课程串音与双时间轴 | 缺少统一任务调度、无防混音互斥保护、缺少倍速/暂停下的录制时间↔原视频时间映射 | 新增 `tasks.py`（`TaskCoordinator`）与 `timeline.py`（`TimelineTracker`），单课 WASAPI 与实验性 `PlayerAudioBrowserCapture` 严格互斥，独立音轨不可用时失败关闭不退回系统环回；为逐字稿和 PPT 帧精确换算 `original_video_time` |
| 11 | 长篇笔记与编辑冲突 | 原 HTTP 服务 `POST` 请求体上限仅 32 KB，保存长篇笔记会 400 报错；旧 `generate` 直接覆盖 `note.json` | 为笔记保存/课件保存/冲突合并路由提升至 4 MiB 限额；接入 `Library.before_generation` + `save_generated_note(..., intelligence=...)` 乐观锁保护，冲突返回 HTTP 409 并保留双方正文供可视化解决 |
| 12 | 导出与界面体验 | 导出下载头缺少 RFC 6266 兼容 ASCII fallback；右下角 Toast 偶发遮挡按钮；移动端下拉框宽度过窄 | 完善 `Content-Disposition` 双参数头；Toast 移至右上角可点击关闭；优化 `<=640px` 响应式堆叠 |

---

## 三、统一架构与模块接入总览

```text
web/ (Notion/Linear/Obsidian 风格原生 HTML/CSS/JS · 7 大页面 · 深浅色主题)
  │  POST /api/* (Host + Origin + X-Lecture CSRF 防护 · 严格 CSP)
  │  GET  /api/export-download/<token> (一次性受控导出下载)
  ▼
replay_companion/__main__.py (LectureServer · 127.0.0.1 · SO_EXCLUSIVEADDRUSE)
  ├── security/        ApiKeyStore (Windows DPAPI) + StructuredLogger (脱敏 JSONL)
  ├── tasks.py         TaskCoordinator (单课 WASAPI / 实验性独立音轨多课 / AI 生成队列 / 模型下载)
  ├── engine.py        Engine (录制控制 / 健康监控 / 断点恢复 / 防休眠 / AI 笔记编排)
  ├── timeline.py      TimelineTracker (双时间轴录制时间 ↔ 原视频时间映射)
  ├── browser.py       BrowserManager + CDPClient + BrowserCapture + PlayerAudioBrowserCapture
  ├── capture.py       Board + Capture (排他写入保护)
  ├── asr.py           SenseVoice CPU 转写 + downloads.ModelDownloader 断点续传与校验
  ├── intelligence/    NoteGenerator + TemplateRegistry + Chunking + Citations + Emphasis + Usage
  ├── library/         Library (SQLite WAL + FTS5 trigram + 乐观锁 + 版本历史 + 回收站)
  ├── exporters/       Markdown/Obsidian ZIP + Word DOCX (OMML) + 离线 A4 PDF
  └── diagnostics/     EnvironmentDoctor + DiagnosticReportExporter (脱敏诊断 ZIP)
```

---

## 四、明确列出的未完成项与未经真实环境验证项

### 未完成功能
1. **自动本地截图 OCR 引擎**：核实原始五个分支均未包含离线 OCR 引擎与模型（如 PaddleOCR/RapidOCR）。本次集成保留并打通了全部 `ocr`/`reference.txt` 检索与引用管道，支持用户在 UI 中维护「课件/OCR 补充文本」或开启视觉模型识图，但**未实现自动对 PPT 截图执行本地 OCR 文字提取**。
2. **多课程任务持久化队列（跨重启自动排队）**：当前多课程任务中心支持运行时实时并行/启停/调速/打点与断点恢复，尚未支持跨进程重启后的自动录制排程队列。

### 未经真实环境验证项（请人工按需复测）
1. **真实校园录播平台播放器兼容与长期独立音轨采集**：实验性 `captureStream()` 独立音轨仅在本地 Chrome Headless 合成 440 Hz / 880 Hz / 1337 Hz 音轨下通过隔离测试，**未经真实学校云课堂（含跨域/受保护媒体、长时间后台挂机、真实暂停/切页）验证**，因此在 UI 中默认关闭并标注实验提示。
2. **真实付费大模型 API 与长时真课端到端压测**：所有自动化测试与浏览器 QA 均使用本地 OpenAI 兼容 Stub，未产生真实云端计费或 2 小时真实录播压测。
3. **真实 SenseVoice 239 MB 在线公网拉取与 CPU 实录转写**：下载器续传/校验/CDN 白名单经单元测试与离线导入验证，未在公网实际拉取 239 MB 模型权重文件。
4. **真实 Windows 桌面 Toast 弹窗展示、WASAPI 设备热拔插与真实系统睡眠拦截**：相关逻辑均通过受控单元测试与模拟状态验证，未等待真实系统进入睡眠或触发桌面真实通知栏视觉弹出。
5. **非 Windows 操作系统（macOS / Linux）**：项目定位为 Windows 10/11 本地桌面工具（依赖 WASAPI、DPAPI、Win32 窗口与电源 API），未在 macOS/Linux 上进行验收。
