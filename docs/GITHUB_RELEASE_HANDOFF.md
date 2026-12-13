# Lecture Desk GitHub 发布交接文档

> 本文档供后续独立发布线程使用。当前集成工作树仅完成本地提交、打包验证与文档更新，**尚未执行 `git push`，尚未创建 Tag，尚未发布 GitHub Release**。

---

## 一、分支与提交状态

- 当前集成工作树为 `C:/Users/cyc/Desktop/lecture-desk-release`（分支 `codex/lecture-release`），已按顺序合入 `codex/ffmpeg-lgpl-compliance`（`7b9641a`）与 `codex/ui-simplify`（`36156fa`），无合并冲突。旧目录与旧存档保留未动。
- **补充集成修复**：在 `pack.py` 白名单补齐 `tests/test_astra_video.py` 与 `tests/test_startup_assets.py`；在 `replay_companion/__main__.py` 为 early 400/500 POST 响应补充 `_drain_small_unread()`，消除 Windows loopback 上传被拒时的 `[WinError 10053]`。
- **原始分支保护状态**：`codex/preview`、`codex/lecture-integration`、`codex/lecture-astra-video`、`codex/ffmpeg-lgpl-compliance`、`codex/ui-simplify` 等分支及各自工作树均未改动。
- **发布版本与 Tag 注意事项**：远端已存在仅含源码的 `v1.0.0-rc.1` Pre-release（指向 `9a09af4`）。请不要强推或移动既有 `v1.0.0-rc.1` Tag；建议在确认版本号后（如升级 `v1.0.0-rc.2` 或 `v1.0.0`）使用新标签触发发布。

### 本地提交拆分清单（Conventional Commits）
1. 合并五个功能分支并解决 `browser.py` 冲突
2. `feat(backend)`: 统一接入安全存储、模型下载、诊断、AI 笔记增强、资料库与多课任务调度
3. `feat(ui)`: 按 Notion/Linear/Obsidian 风格全面重构七大核心页面与深浅色设计系统
4. `fix(qa)`: 修复 Windows 端口独占绑定、导出中文文件名头、Toast 遮挡与移动端布局并更新打包清单
5. `docs(release)`: 更新 README 并补充集成报告、测试报告与 GitHub 发布交接文档
6. `feat`: 合并云课堂离线下载模块（`codex/lecture-offline`）
7. `feat(offline)`: 升级为离线高速解析优先架构（音频独立解码/Range 按需读取、稀疏 PPT、WinRT OCR、多机位、时间区间、内容过滤、多阶段缓存、本地视频联动播放、资源策略与独立存储管理）
8. `docs(offline)`: 补充离线处理使用说明、API 契约、轻量化性能测试报告并更新打包白名单
9. `feat(phase1)`: 统一音视频导入管线、字幕逐字稿导出与自动章节划分
10. `feat(phase2)`: 完成提取课件 PDF、参考课件辅助理解、跨课次期末复习总结与发布前体验打磨并冻结功能范围

### 交给 Codex / 发布流程做最终验收的注意事项
- 确认 `git status` 干净，且 `pack.py` 生成的 `dist/lecture-desk-source.zip` 包含所有 Phase 1、Phase 2 与 Astra 可选直传模块（`astra_video.py`、`chapters.py`、`subtitles.py`、`slide_deck.py`、`courseware.py`、`review.py`、`errors.py` 及全部离线/资料库模块）并严格排除 `data/`、`.venv/`、`node_modules/`。
- Windows 产物仅使用[构建指南](BUILD_GUIDE.md)中的方案 A。保留测试环境的 PyPI 编码器用于造样，禁止将该环境用于 PyInstaller。旧轮子版没有对应源码证据，禁止混发。
- 依赖变更：`requirements.txt` 仅新增 1 项轻量纯 Python 依赖 `pypdf>=5,<8`（用于解析参考 PDF 课件，`.pptx` 使用标准库 `zipfile` + XML 零外部依赖解析，不依赖 Microsoft Office）。
- 在发布说明中如实标注：离线解析、提取课件、参考课件匹配与跨课次总结均基于本地合成短样本与 Mock AI 完成验证，尚未执行真实完整 90 分钟课堂或真实付费 API 实测；「提取课件」明确标注为视频画面整理版而非可编辑 PPT。

---

## 二、发布前强制核查清单

在发布线程执行推送与创建 GitHub Release 前，请逐项确认：

- [ ] **隐私与安全红线复检**：确认 `git status` 与待推送提交中不包含 `data/`、`config.json`、`*.wav`、`*.mp4`、`*.onnx`、`*.sqlite3`、`*.jsonl`、任何 API Key、Cookie、学校票据或个人课堂数据。
- [ ] **许可合规核对**：确认遵循 [LICENSE](../LICENSE)（`AGPL-3.0-or-later`）；源码发行包不附带第三方二进制依赖或模型权重。
- [ ] **重新生成源码发行包**：在目标发布提交上运行：
  ```powershell
  .\.venv\Scripts\python.exe -X utf8 pack.py
  ```
  产物路径：`dist/lecture-desk-source.zip`（显式白名单源码包，不含 `.git/`、`data/`、`.venv/`、`node_modules/`）。
- [ ] **计算发行包 SHA-256 校验值**：
  ```powershell
  Get-FileHash .\dist\lecture-desk-source.zip -Algorithm SHA256
  ```
- [ ] 发布获授权后，在包含合规改造的目标提交上手动运行 `release.yml`。使用已指向该提交的同版标签。工作流调用 `.github/actions/windows-package` 构建并审计，上传前重新核对哈希，仅创建草稿。按[检查单](RELEASE_CHECKLIST.md)核对同页源码与二进制。

---

## 三、建议 GitHub Release 说明草稿（`v1.0.0-rc.1`）

```markdown
## Lecture Desk · 课堂实录统一集成候选版（含界面精简、启动提速与 Windows LGPL 媒体重建）

Windows 版动态使用 FFmpeg 8.1.3（LGPL-2.1-or-later）。同页 `LectureDesk-1.0.0-rc.1-third-party-corresponding-source.zip` 提供 FFmpeg 与 PyAV 18.1.1 的对应源码、配置和构建脚本。替换方法见 `THIRD_PARTY_NOTICES.md`。

面向大学生的 Windows 10/11 本地优先课堂录播整理、中文离线语音识别与可追溯复习笔记工具。

### 本版本核心更新
- **全新工作台与 7 大核心视图**：融合 Notion / Linear / Obsidian 的简洁专业体验，浅色暖白 + 低饱和青绿品牌色 + 完整曜石深色模式，全套统一线性 SVG 图标与移动端响应式支持。
- **录制稳定性与崩溃恢复**：录制健康实时监控、15 秒原子断点续录、PCM WAV 修复、Windows 防自动休眠、磁盘空间预警停录与桌面/网页提醒。
- **多课程录制任务中心与零串音保护**：统一任务状态面板；默认单课稳定模式（WASAPI 系统环回），提供显式开启的实验性多课独立音轨并行模式（`captureStream()`，不支持时严格失败关闭，绝不退回系统混音）及录制时间↔原视频双时间轴对齐。
- **可追溯 AI 笔记增强**：6 套内置模板（标准/精讲/速记/康奈尔/药学/数理）+ 自定义模板管理、长课有界分层合并、来源引用校验、明确区分老师强调/排除与 AI 推测、单课 Token/费用统计、支持取消与失败分段独立重试。
- **本地课程资料库与离线多格式导出**：SQLite FTS5 trigram 连续中文全文搜索、分屏 Markdown + KaTeX 编辑、乐观锁冲突保护、历史版本回溯、回收站与二次确认彻底删除；支持导出 Markdown/Obsidian ZIP（单课/整课）、Word (.docx 原生 OMML 公式)、本机离线 A4 PDF 与独立 HTML。
- **安全存储与环境诊断**：Windows 当前用户 DPAPI 加密保存 API Key（支持旧明文一键迁移、换地址 fail-closed）、SenseVoice 断点续传/SHA-256 校验/离线导入、只读环境体检与固定白名单脱敏诊断 ZIP 导出。

### 已知限制与实验性说明
- 「提取课件」导出的 PDF 为**视频画面整理版**（仅整理课堂实际出现的画面），不宣称恢复原始可编辑 PPT；开启「自动识别与裁剪 PPT 区域」为可选开关，默认整帧去重以防误裁边缘公式或板书。
- Windows 本地 PPT OCR 默认调用系统内置 WinRT `OcrEngine`（已安装 `rapidocr-onnxruntime` 时优先使用）；纯扫描图片型参考 PDF 暂不支持直接提取文字。
- 实验性多课独立音轨并行模式仅通过本地合成媒体隔离验证，尚未在真实校园录播播放器完成长期验证，默认关闭。

### 快速启动（Windows 10/11）
1. 解压 `lecture-desk-source.zip` 至本地目录（支持中文路径）。
2. 确保已安装 64 位 Python 3.12、Node.js 24 以及 Microsoft Edge 或 Google Chrome。
3. 双击 `start.bat` 自动安装依赖并打开本机控制台（仅监听 `127.0.0.1`）。
```
