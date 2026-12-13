# Lecture Desk 全仓库独立代码审查报告（Release Candidate `v1.0.0-rc.1`）

- **审查日期**：2026-12-13（已包含 `GPT-6.3 Astra` 可选直传视频理解与发布前只读代码审核修复）
- **审查分支 / 工作树**：`codex/lecture-release`（合入 `codex/lecture-astra-video` 并完成发布前只读审核发现的 P0/P1/P2 修复）
- **审查范围**：全部 Python 后端模块（39 个文件）、原生 Web 前端（`web/index.html`, `web/app.js`, `web/style.css`）、浏览器采集脚本（`player_audio.js`）、离线解析/提取课件/参考课件/跨课次复习模块、打包脚本及全部测试套件。

---

## 一、发现问题与修复清单（按严重程度分级）

### P0（阻塞独立客户端打包 / 运行正确性 — 已全部修复）

1. **PyInstaller 冻结模式资源路径与用户数据目录未分离**
   - **定位**：`replay_companion/__main__.py`（`ROOT = Path(__file__).resolve().parents[1]`）、`replay_companion/exporters/pdf.py`（`MODULES` 硬编码源码相对路径）、`replay_companion/browser.py`（`player_audio.js` 直接相对源码读取）。
   - **风险**：脱离源码目录运行 `LectureDesk.exe` 时无法加载 `web/`、`node_modules/`（KaTeX/markdown-it）与 `player_audio.js`，且安装版写入 `Program Files` 会因权限失败或升级覆盖用户笔记。
   - **修复**：新增 [runtime.py](file:///C:/Users/cyc/Desktop/lecture-desk-release/replay_companion/runtime.py) 统一解析 `resource_root()`、`app_dir()`、`default_data_dir()`；便携版使用 `<exe_dir>/data`，安装版（`installed.marker` 或只读安装目录）自动使用 `%LOCALAPPDATA%\LectureDesk\data`；同步改造 `__main__.py`、`exporters/pdf.py`、`browser.py` 并通过中文路径独立解压 `LectureDesk.exe` 实测验证。

2. **屏幕框选子进程在冻结 EXE 中失效**
   - **定位**：`replay_companion/__main__.py` `select` 动作硬编码 `[sys.executable, "-m", "replay_companion.region"]`。
   - **风险**：冻结后 `sys.executable` 为 `LectureDesk.exe`，调用 `-m` 会报错或重复启动控制台。
   - **修复**：将 `replay_companion/region.py` 封装为可调用 `run_region_picker()`，在 `__main__.py` 增加 `--region-picker` 内部子模式，冻结环境自动调用 `[sys.executable, "--region-picker"]`。

3. **版本号分散且缺少安全更新检查机制**
   - **定位**：原 `APP_VERSION` 仅定义在 `provider.py`，`package.json` 无版本号，EXE 元数据与 UI 均未统一。
   - **修复**：新增单一版本真源 [version.py](file:///C:/Users/cyc/Desktop/lecture-desk-release/replay_companion/version.py)（`1.0.0-rc.1`）与只读安全更新检查 [updater.py](file:///C:/Users/cyc/Desktop/lecture-desk-release/replay_companion/updater.py)（严格校验官方 GitHub Releases 链接、区分稳定版/预发布版、支持启动可选检查、离线降级不阻塞，绝不自动执行远程安装程序）；同步 `package.json`、EXE `VSVersionInfo`、`LectureDesk.iss` 与前端界面。

### P1（并发安全、密钥防泄漏与体检完整性 — 已全部修复）

4. **同一课程 `sessionId` 重复入队离线任务的并发竞态**
   - **定位**：`replay_companion/tasks.py` `enqueue_offline_task`。
   - **风险**：快速重复点击「增量重算」会导致两个工作线程同时读写同一课程目录的 `stage_cache.json` 与 `board-*.jpg`。
   - **修复**：在 `enqueue_offline_task` 加锁校验，若该 `sessionId` 已有 `queued`/`running`/`paused` 任务则明确拒绝并发重入。

5. **离线任务队列持久化未显式过滤敏感字段**
   - **定位**：`replay_companion/tasks.py` `_persist_queue` 写入 `data/offline_queue.json`。
   - **风险**：若调用方在任务参数中夹带 `apiKey`/`authorization`/`cookie`/`token`，可能意外落盘。
   - **修复**：入队与落盘前双重过滤敏感键名，并补充自动化回归测试验证 `offline_queue.json` 绝不含密钥。

6. **环境体检未覆盖 Phase 2 新增依赖 `pypdf` 及冻结模式前端资源检查**
   - **定位**：`replay_companion/diagnostics/environment.py`。
   - **修复**：补充 `pypdf` 依赖检测，并在冻结模式下同样校验内置 KaTeX / markdown-it 离线资产完整性。

### P2（体验与质量打磨 — 已全部修复）

7. **PDF 导出降级路径与浏览器 `/favicon.ico` 404**
   - **定位**：`replay_companion/exporters/pdf.py`（确保缺失 KaTeX 时可正常降级并通过单测）、`replay_companion/__main__.py`（补充 `/favicon.ico` 路由消除浏览器控制台 404 报错）。
8. **模型下载意外异常缺少人话中文提示**
   - **定位**：`replay_companion/tasks.py` 模型下载线程异常兜底接入 `friendly_model_download_error`。
9. **Phase 2 课件逐步动画去重与摄像头过滤阈值细化**
   - **定位**：`replay_companion/slide_deck.py` 与 `replay_companion/courseware.py` 中文术语提取（已由 `test_phase2_features.py` 锁定回归）。

### P3（已确认合理或留待后续迭代）

- 本地 WinRT OCR PowerShell 守护进程当前依赖系统已安装对应 OCR 语言包；非 Windows 平台或精简版 Windows 需安装 `rapidocr-onnxruntime` 或手工维护补充文本（已明确写入提示与 `KNOWN_ISSUES.md`）。
- 开源构建尚未购买商业 EV 代码签名证书，Windows SmartScreen 首次运行可能弹出未知发布者提示（已在发布说明、便携版说明、安全策略与 `RELEASE_CHECKLIST.md` 明确标注）。

---

## 二、各模块真实完成度评估

| 模块 | 状态 | 真实证据 |
| :--- | :--- | :--- |
| 离线高速解析、多机位、区间处理、内容过滤、8 阶段缓存 | **已实现并验证** | `test_offline_pipeline.py` (8/8) + `test_offline_video.py` (6/6) |
| 统一音视频导入、字幕/逐字稿导出、自动章节划分（Phase 1） | **已实现并验证** | `test_phase1_features.py` (9/9) |
| 提取课件（视频画面整理版 PDF）、参考课件辅助理解、跨课次复习（Phase 2） | **已实现并验证** | `test_phase2_features.py` (5/5) |
| 单课录制、防崩溃恢复、实验性多课独立音轨隔离 | **已实现并验证（合成环境）** | `smoke.py` (25/25) + `audio_isolation_smoke.py` (FFT 零串音通过) |
| 本地课程库、SQLite FTS5 搜索、版本历史与多格式导出 | **已实现并验证** | `tests/library` (17/17) + `tests/exporters` (10/10) |
| AI 笔记增强（6 模板、分段合并、引用校验、费用统计） | **已实现并验证（Mock AI）** | `tests/intelligence` (29/29) |
| DPAPI 安全存储、脱敏日志、可信模型下载、环境诊断 | **已实现并验证** | `tests/security` (14) + `tests/downloads` (14) + `tests/diagnostics` (6) |
| 统一版本管理、安全更新检查、Windows 独立客户端打包 | **已实现并验证** | `test_release_candidate.py` (5/5) + 独立中文路径 `LectureDesk.exe` 实测 |
| GitHub Actions CI & Draft Release 工作流 + 开源包装 | **源码包就绪 / 二进制包受 PyAV-FFmpeg 许可门禁阻塞** | `.github/workflows/ci.yml`, `release.yml`, `THIRD_PARTY_NOTICES.md` 等（见下方未闭合阻塞项） |
| GPT-6.3 Astra 直接从视频生成笔记（可选 · 默认关闭） | **已实现并验证（合成短视频 + Mock API + 实浏览器验收）** | `tests/test_astra_video.py` + 实浏览器验收；尚未调用真实付费线上 API |

---

## 三、当前已知发布阻塞（公开发布前必看）

- **Windows 独立二进制包 PyAV/FFmpeg 对应源码与 Copyleft 许可全文门禁（未闭合）**：`av==18.1.1` 预编译轮子在 `av.libs/` 中捆绑了 `--enable-version3 --enable-libx264 --enable-libx265` 构建的 FFmpeg DLL、`libx264-165.dll`/`libx265.dll`（GPL-2.0+）及 `libiconv-2.dll`（LGPL-2.1+）。已移除未使用的 `opencv_videoio_ffmpeg4140_64.dll` 并补齐本地可收集的 `THIRD_PARTY_LICENSES/`，但仓库尚缺 GPL-3.0/LGPL-3.0/GPL-2.0/LGPL-2.1 全文及与打包 DLL 精确匹配的 Corresponding Source 归档，公开发布 Windows 独立二进制包前必须先闭合该合规门禁。
