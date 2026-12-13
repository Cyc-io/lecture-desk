# Lecture Desk 统一集成任务计划（TASK_PLAN.md）

> 集成工作树：`C:\Users\cyc\Desktop\lecture-desk-integration`
> 集成分支：`codex/lecture-integration`（基于 `codex/preview@a272d8a`）
> 原始分支与工作树状态：全部保留，未做修改。

---

## 一、原始五分支实际交付核实

| 分支 | Commit | 实际交付内容 | 交接文档指出的未完成/待接入项 |
| :--- | :--- | :--- | :--- |
| `codex/preview` | `a272d8a` | 单课浏览器 CDP + WASAPI 录课、手动窗口/区域录屏、本地/HTTPS MP4 导入、SenseVoice CPU 本地转写、P0 实验性 `player_audio.js` 播放器级音频隔离与 `audio_isolation_smoke.py`、`CDPClient.player(speed, probe=False)` + `self.selected` | **未实现**多课程任务调度、**未将** `player_audio.js` 接入录课流程、**未实现**本地 OCR 引擎、**未实现**双时间轴（录制时间↔原视频时间）映射；真实云课堂播放器隔离未经验证 |
| `codex/recording-reliability` | `7148541` | `health.py`、`recovery.py`、`power.py`、`storage_monitor.py`、`notifications.py`，以及 `engine.py`/`browser.py`/`capture.py`/`__main__.py`/`smoke.py`/`web/*` 接入 | 单任务引擎；`NotificationManager.emit` 在锁内同步调 PowerShell Toast；`player()` 需合并 `probe`/`self.selected` |
| `codex/lecture-security` | `36ac972` | `security/api_keys.py`（Windows DPAPI）、`security/logging.py`（JSONL 脱敏日志）、`downloads/model_downloader.py`（断点续传+SHA-256）、`diagnostics/environment.py`、`diagnostics/report.py`（脱敏诊断 ZIP）+ 单元测试 | 独立模块，尚未接入 `provider.py`/`asr.py`/`engine.py`/`__main__.py`/前端；`environment.py` 待补库依赖与不存在目录磁盘检查修复 |
| `codex/lecture-intelligence` | `f561aac` | `intelligence/`（`models.py`, `templates.py`, `chunking.py`, `citations.py`, `emphasis.py`, `usage.py`, `generator.py`）+ 单元测试 | 独立模块，尚未接入 `engine.py`/`provider.py`/`__main__.py`/前端；`OpenAIProvider` 仅返字符串需返回 `usage` |
| `codex/lecture-library` | `755db01` | `library/core.py`（SQLite FTS5 trigram、乐观锁 revision、版本历史、回收站/永久删除、元数据管理）、`exporters/`（Markdown/Obsidian、Word DOCX+OMML、无头浏览器 PDF）+ `requirements-library.txt` + 单元测试 | 独立模块，尚未接入 `engine.py`/`__main__.py`/前端；`save_generated_note` 需支持保存 `intelligence` 元数据 |

> **关键核实结论**：原始五分支均未包含本地离线 OCR 模型/引擎实现。集成阶段保留完整 OCR/课件文本接口（支持 `reference.txt` 录入/编辑、展示和检索 `note.ocr`/`reference.txt`、并支持开启视觉模型读取 PPT 关键帧），同时将在最终交付文档中明确说明自动本地截图 OCR 尚未实现。

---

## 二、阶段进度跟踪

- [x] 阶段 0：检查 git status / worktree / branch / commit 与全部交接文档
- [x] 阶段 1：创建独立 Worktree (`lecture-desk-integration`) 与 `codex/lecture-integration` 分支，建立 `TASK_PLAN.md`
- [x] 阶段 2：无损合并 5 个分支并解决冲突（`browser.py`, `pack.py`, `README.md`）+ 跑通全部基线测试 -> 本地提交 1 (`1bdf65e`)
- [x] 阶段 3：全面代码审查与后端统一架构接入（DPAPI 安全存储、结构化脱敏日志、模型下载管理与 SenseVoice 集成、环境诊断与 ZIP 导出、AI 增强生成+模板+费用+取消/分段重试、本地资料库+版本历史+冲突保护+多格式导出、多任务调度中心+实验性独立音轨隔离+双时间轴对齐+音频串音防护+锁外异步 Toast）-> 本地提交 2
- [x] 阶段 4：UI/UX 全面重构（Notion/Linear/Obsidian 风格、暖白+低饱和青绿、完整深色模式、统一 SVG、7 大真实页面全部直连真实后端）-> 本地提交 3 (`9a43132`)
- [x] 阶段 5：全面自动化测试、真实浏览器多分辨率/深浅色/中文路径/多任务/异常状态/长篇笔记视觉与交互验收、打包解压启动验收、`pip check`、`start.bat --smoke` -> 修复所有问题 -> 本地提交 4 (`78ab0b1`)
- [x] 阶段 6：更新 `README.md`、`requirements.txt`、`start.bat`、`pack.py`，生成集成报告、测试报告、GitHub 发布交接文档 -> 本地提交 5

---

## 三、合并冲突解决计划

仅 3 个文件存在 `codex/preview@a272d8a` 与 `codex/recording-reliability@7148541` 冲突：
1. `replay_companion/browser.py`：`CDPClient.player` 合并为 `player(self, speed, probe=False, *, resume_time=None)`，同时保留 `self.selected`、`probe` 探测分支与 `resume_time` 断点续录逻辑和 `decoded`/`network`/`seeking` 字段及 `login_state()`。
2. `pack.py`：保留两边所有文件，并后续补充 `security/`、`downloads/`、`diagnostics/`、`intelligence/`、`library/`、`exporters/`、`tasks.py`、更新后的文档与模块文件白名单。
3. `README.md`：保留两边内容，后续按集成后完整功能统一更新。

---

## 四、代码审查已识别问题与修复清单

1. **并发与阻塞**：`NotificationManager.emit()` 在 `Engine.lock` 内同步执行 `subprocess.run(powershell.exe, timeout=4)`，会阻塞 `/api/status` 和心跳 -> 改为先入队列，Windows Toast 在后台守护线程异步触发（不阻塞主锁，且保持 `test_notification_falls_back_to_web_and_respects_opt_out` 等同步测试行为可控/兼容）。
2. **文件排他写毫秒碰撞**：`Capture.sample` / `Capture.audio` 使用 `open("xb")` 按毫秒命名，若短时间内同毫秒写入会抛 `FileExistsError` -> 碰撞时递增毫秒号（保留排他写语义，不覆盖旧文件）。
3. **健康监控错误类型对齐**：`engine._watch` 磁盘临界时设置 `error_kind = "disk"` 而 `health.py` 识别 `"disk_critical"` -> 统一为 `"disk_critical"`。
4. **环境诊断磁盘检查 Bug**：`EnvironmentDoctor.run()` 在 `data_dir` 尚未创建但父目录可写时，直接对不存在的 `self.data_dir` 调用 `shutil.disk_usage()` 抛 `FileNotFoundError` -> 向上取最近存在的目录。
5. **环境诊断依赖清单补全**：`EnvironmentDoctor.DEPENDENCIES` 补充 `docx` (`python-docx`) 和 `PIL` (`Pillow`)，并修正 Node/npm 说明。
6. **模型下载器与 HuggingFace CDN 重定向及存储清理兼容**：
   - `asr.py` 迁移到 `ModelDownloader`，明确配置 SenseVoice SHA-256/大小/HTTPS 源，并将 HuggingFace 与 hf-mirror 官方 CDN 跳转主机纳入 `trusted_hosts`（严禁接受任意未信任域名），支持暂停/恢复/取消、离线导入与缓存校验复用。
   - `storage_monitor.py` 忽略 `.lock` 锁文件，清理 `.part`/`.part.json` 临时断点（录音/生成/下载进行中拒绝清理）。
7. **API Key 明文泄露风险修复**：
   - `config.json` 彻底停止写入明文 `apiKey`（Windows 使用 `ApiKeyStore` DPAPI 加密为 `apiKeyEncrypted` + `apiKeyEndpoint`）；旧明文配置在 `status` 中标记 `needsMigration: true`，支持显式迁移接口；更换 `baseURL` 严格 `fail-closed` 拒绝自动复用旧密钥。
   - 保持对旧配置字段 `textModel`、`asrApiKey`、`vlApiKey`、`browserUrl` 兼容迁移。
8. **AI 笔记生成与真实 Token 统计**：
   - `OpenAIProvider` 增加返回 `usage` 的接口（`complete_with_usage` 或适配包装），供 `NoteGenerator` 精确统计 `prompt_tokens`/`completion_tokens`/`cached_tokens`；原 `complete()` 保持向后兼容。
   - `Engine.generate` 接入 `NoteGenerator` + `TemplateRegistry` + `SummaryCache` + `CancellationToken` + `Library.before_generation` / `save_generated_note`（乐观锁防覆盖手改笔记，冲突返回 409 与差异给前端解决！）。
   - `Library.save_generated_note` 增加可选 `intelligence` 字段持久化（含模板、引用校验、重点提取、分段状态、费用统计）。
9. **多课程音频串音防护与双时间轴对齐**：
   - 新增 `TaskCoordinator` (`replay_companion/tasks.py`)：
     - 统一管理录制任务、生成任务、导入任务、模型下载任务与断点恢复任务。
     - 单课模式（WASAPI 系统环回）严格互斥：不允许多个 WASAPI 录课并行，也不允许 WASAPI 与独立音轨混跑。
     - 实验性多课程并行模式：使用 `player_audio.js` 播放器级独立采集，单 tab 单独立采集会话，上限 3 路并发；**不支持独立音轨时严格失败关闭并提示切换单课模式，绝不静默退回 WASAPI 混音**；默认关闭，需用户在 UI 显式开启并展示“实验性功能”提示。
     - 每个浏览器录制任务记录双时间轴映射点 `timeline`（`recordedTime`, `videoTime`, `rate`, `paused`），为逐字稿和 PPT 关键帧精确换算 `original_video_time`（支持倍速、暂停、手动调速与断点续录）。
10. **HTTP 服务安全与边界**：
    - 保持本地 `127.0.0.1` 监听、`Host`/`Origin`/`X-Lecture` CSRF 防护、CSP 严格策略。
    - Library API 过滤内部文件系统路径（`path`/`directory`）与原始异常堆栈，所有导出路径绑定到用户本地受控导出目录（默认 `data/exports/` 或经过安全校验的本地目录，禁止路径穿越）。
    - 录制中/生成中的会话禁止软删除或永久删除。

---

## 五、统一 HTTP API 接口契约

所有 `/api/*` 接口沿用 `POST`（或严格校验 `Host` + `Origin` + `X-Lecture: 1` 的 REST 路由），保持现有 `/api/*` 向后兼容（保障原 `smoke.py` 通过），新增路由采用统一命名并全部返回脱敏 JSON：

### 1. 基础配置、安全与首次引导
- `POST /api/init`：返回脱敏配置（不含明文/密文 Key）、`keyStatus`（`hasKey/protected/endpointMatches/needsMigration/reason`）、`presets`、`templates`、`preferences`、`onboardingCompleted`、`appVersion`
- `POST /api/settings`：保存模型配置、模板默认设置、价格表 `notePrices`、视觉开关、额外要求 `noteRequirements`；API Key 走 `ApiKeyStore` DPAPI 加密保存，绝不回传前端
- `POST /api/key-migrate`：显式将旧版明文 `apiKey` 迁移至 DPAPI
- `POST /api/key-test`：真实调用 `/models` 或最小连通校验测试当前已保存/输入端点与密钥连通性
- `POST /api/models`：拉取可用模型列表
- `POST /api/preferences`：保存通知开关、主题偏好、默认导出目录、是否完成首次引导、实验性多课并行开关

### 2. 录制、多课程任务中心与恢复
- `POST /api/status`：统一工作台 & 任务中心快照（兼容原 `recording/session/health/storage/recoveries/notificationEvents` 字段 + 新增 `tasks` 列表、多课活跃录制、生成任务进度、下载任务进度）
- `POST /api/windows`、`POST /api/select`、`POST /api/start`、`POST /api/stop`、`POST /api/bookmark`
- `POST /api/browser-open`、`POST /api/browser-tabs`、`POST /api/browser-probe`（探测指定 tab 播放器信息及是否支持独立音轨隔离）
- `POST /api/browser-start`（单课模式或当 `isolated: true` 时启动独立音轨录制任务）
- `POST /api/tasks`、`POST /api/task-stop`、`POST /api/task-pause`、`POST /api/task-resume`、`POST /api/task-bookmark`、`POST /api/task-rate`、`POST /api/task-cancel`（按 `taskId` 管理多课程录制或生成任务）
- `POST /api/recovery-continue`、`POST /api/recovery-continue-screen`、`POST /api/recovery-notes`、`POST /api/recovery-abandon`
- `POST /api/file`、`POST /api/link`（导入本地/公网 MP4）

### 3. AI 笔记增强、模板与重试
- `POST /api/generate`：使用 `NoteGenerator` + `Library` 乐观锁生成笔记（支持 `templateId`, `chunkStrategy`, `userRequirements`, `expectedRevision`；冲突返回 HTTP 409 + 双方内容供前端差异解决）
- `POST /api/generate-start` / `POST /api/generate-cancel` / `POST /api/generate-retry-chunks` / `POST /api/generate-resolve-conflict`（异步后台任务模式、取消、单独重试失败分段、手动解决编辑冲突）
- `POST /api/templates`、`POST /api/template-save`、`POST /api/template-delete`（内置 + 自定义模板持久化到 `data/templates.json`）

### 4. 课程资料库、全文搜索、版本历史与导出
- `POST /api/courses`（兼容旧版，切至 Library 排除软删除）
- `POST /api/detail`（兼容旧版，补充元数据、`revision`、`version`、`intelligence`、`timeline`、`referenceText`）
- `POST /api/library/sessions`、`POST /api/library/session`、`POST /api/library/metadata`（更新学期/教师/周次/节次/标签/收藏）
- `POST /api/library/search`（全文中文搜索，支持 course/teacher/note/transcript/ocr/tag、时间范围、标签交集）
- `POST /api/library/note-save`（乐观锁 `expectedRevision` 保存手动编辑）
- `POST /api/library/reference-save`（保存/更新本课 `reference.txt` 课件/补充文字并更新索引）
- `POST /api/library/versions`、`POST /api/library/version`、`POST /api/library/version-restore`
- `POST /api/library/delete`（软删除）、`POST /api/library/trash`、`POST /api/library/trash-restore`、`POST /api/library/trash-purge`（显式二次确认 `confirmed: true`）
- `POST /api/library/scan`、`POST /api/library/rebuild`
- `POST /api/library/export`（导出 Markdown 单课/整课文件夹或 ZIP、Word DOCX、PDF、独立 HTML，输出到受控本地导出目录并返回文件名及直接下载端点 `GET /api/export-download/<token>`！）

### 5. 模型下载、存储管理与环境诊断
- `POST /api/models-local`（本地 SenseVoice 模型清单、校验状态、缓存占用、下载任务状态）
- `POST /api/model-download-start`、`POST /api/model-download-pause`、`POST /api/model-download-resume`、`POST /api/model-download-cancel`、`POST /api/model-import`（支持离线导入校验）
- `POST /api/storage-preview`、`POST /api/storage-clear`
- `POST /api/diagnostics`（运行 `EnvironmentDoctor`，返回脱敏检查结果）
- `POST /api/diagnostics-export`（调用 `DiagnosticReportExporter` 生成脱敏诊断 ZIP 并提供安全下载）

---

## 六、UI/UX 重构设计（7 大核心视图）

风格定位：融合 Notion 的清晰层次、Linear 的克制高效与 Obsidian 的知识管理质感；浅色暖白 (`#FAF9F6` / `#FFFFFF`) + 低饱和青绿品牌色 (`#1E6F64` / `#2A8A7D`) + 完整深色模式 (`#141716` / `#1C201F`) + 统一 1.5px 线性 SVG 图标 + 响应式侧栏布局。

1. **工作台（Dashboard）**：全局状态概览、快速开始录课（云课堂/窗口/导入）、当前录制/任务快览、异常恢复横幅、最近课程与存储/环境健康摘要。
2. **多课程录制任务中心（Tasks）**：单课稳定录制 + 实验性独立音轨多课并行开关（含兼容探测、并发上限、零串音保护提示）、活跃任务实时监控（音画进度、双时间轴、音量表、实际倍速、健康告警、暂停/调速/打点/停录）、AI 生成队列（分段进度、取消、失败分段重试、Token 与费用统计）、模型下载进度与断点恢复管理。
3. **课程资料库与全文搜索（Library）**：多维度筛选（课程分组、标签、收藏、学期/教师、回收站）、实时中文全文搜索（高亮命中片段、来源分类徽章、时间戳定位）、快速元信息编辑、软删除与回收站彻底删除二次确认。
4. **沉浸式笔记阅读器（Reader）**：三栏/双栏可切换（目录大纲 + 渲染正文 + 侧边素材栏），完整 KaTeX 公式、PPT 关键帧画廊（点击放大 + 录制时间/原视频时间双标）、课堂重点追踪面板（老师明确强调 / 明确排除 / AI 推测 / 待核对分区）、可点击来源引用 `[课堂 mm:ss · id]` 直接联动定位到对应逐字稿或 PPT 帧、费用与引用校验摘要条。
5. **笔记编辑、历史版本与导出（Editor & Export）**：原生分屏 Markdown 编辑 + 实时 KaTeX 预览、乐观锁版本冲突可视化对比与合并解决、历史版本时间线预览与一键恢复、课件/补充文本（`reference.txt`）管理、多格式导出面板（Markdown/Obsidian ZIP、Word DOCX、A4 PDF、独立 HTML，一键触发后端真实生成并下载/定位）。
6. **首次使用引导（Onboarding）**：首次启动非侵入式分步向导（环境就绪检查 → API 服务配置与测试 → 语音模型状态 → 开始第一堂课），可随时跳过或在设置中重新打开。
7. **设置中心（Settings）**：API 端点与模板预设、DPAPI 密钥保护状态与旧明文迁移、API 连通性真实测试、AI 笔记模板管理（6 套内置 + 自定义增删改）与模型价格表配置、本地模型下载管理（暂停/恢复/取消/离线导入）、存储空间分布与安全缓存清理预览、环境诊断体检表与脱敏诊断 ZIP 导出、通知与外观主题设置。
