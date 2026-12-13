# Lecture Desk 本地 HTTP API 契约（离线解析与联动扩展）

> 服务严格仅绑定 `127.0.0.1`，所有 `POST /api/*` 均强制校验 `Host`、`Origin` 与 `X-Lecture: 1`；不暴露任意文件系统路径读取接口，不向前端返回原始云课堂媒体地址或浏览器凭据。

## 一、离线解析、多机位与智能推荐

| 接口 | 方法 | 请求关键字段 | 响应 / 说明 |
| :--- | :--- | :--- | :--- |
| `/api/offline-tracks` | POST | `{ tabId }` | 只读探测云课堂授权 MP4 轨道（不含原始 URL），返回 `supported`, `reason`, `tracks`, `multicam`, `recommendation`。不支持时明确返回原因，不静默切换录制。 |
| `/api/offline-probe-local` | POST | `{ paths: string[], mode? }` | 快速探测 1–3 个本地 MP4 多机位特征、指纹查重 `duplicates`、模式推荐 `recommendation` 与磁盘预估 `capacityEstimate`。 |
| `/api/recommend-mode` | POST | `{ duration, sizeBytes, hasAudio, hasVideo, supportsOffline, confirmedSpeed? }` | 基于 `data/speed_history.json` 真实历史速度推荐模式；无足够历史数据时 `estimatedSeconds: null`、`estimateLabel: "暂无法估算"`。 |
| `/api/offline-enqueue` | POST | `{ course, mode, sourceKind, tabId?/filePath?, audioTrackKey?, slideTrackKey?, slideOffsetSec?, timeRanges?, enableOcr?, enableFilter?, vision?, keepVideo?, templateId?, assets?, ... }` | 入队异步离线解析任务，返回含真实 `stages` 的任务对象。非 `assets_only` 需通过模型目标校验。 |
| `/api/offline-upload` | POST | Body 为 MP4 二进制流，Header `X-Video` 为 URL 编码 JSON 元数据 | 分块（1 MiB）流式落盘校验 `ftyp` 后入队，避免大文件占满内存。 |
| `/api/offline-batch` | POST | `{ items: [...] }` | 批量入队（1–20 项）。 |
| `/api/offline-task-pause` / `resume` / `cancel` / `retry` | POST | `{ taskId }` | 控制队列任务暂停、恢复、取消及从最近完成缓存阶段断点重试。 |
| `/api/offline-reprocess` | POST | `{ sessionId, mode?, templateId?, timeRanges?, ... }` | 对已有课程发起增量重算，自动复用未变更阶段缓存。 |
| `/api/resource-policy` | POST | `{ policyId?, netConcurrency?, cpuConcurrency?, aiConcurrency? }` | 查询或更新 `eco` / `balanced` / `performance` 资源策略及真实信号量并发上限。 |

## 二、本地媒体联动播放、过滤与板书

| 接口 | 方法 | 请求关键字段 | 响应 / 说明 |
| :--- | :--- | :--- | :--- |
| `/api/media/<sessionId>` | GET / HEAD | Header 可带 `Range: bytes=start-end` | 仅限已登记在 `MediaRegistry` 白名单内的 `.mp4`；支持 HTTP 206 Range 按 256 KiB 分块流式传输，未登记/越权/符号链接统一 404。 |
| `/api/board/<sessionId>/<board-xxx.jpg>` | GET | 路径参数严格正则校验 | 读取单课提取的 PPT 关键帧（支持 `assets_only` 模式直接预览）。 |
| `/api/session/media-link` | POST | `{ sessionId, filePath }` | 验证 MP4 头并重新关联已移动的本地视频文件。 |
| `/api/session/media-position` | POST | `{ sessionId, positionSec }` | 持久化该课程上次播放位置。 |
| `/api/session/media-delete-downloaded` | POST | `{ sessionId, confirmed: true }` | 仅允许在显式二次确认下删除 `data/videos/` 内下载的视频；拒绝删除用户手动导入的原始视频，绝不删除笔记与逐字稿。 |
| `/api/session/filter-report` | POST | `{ sessionId }` | 返回非破坏性内容过滤报告。 |
| `/api/session/filter-restore` | POST | `{ sessionId, segmentId?, restoreAll? }` | 恢复单段或全部被过滤片段并同步刷新逐字稿索引。 |

## 三、独立存储空间管理

| 接口 | 方法 | 请求关键字段 | 响应 / 说明 |
| :--- | :--- | :--- | :--- |
| `/api/storage-detail` | POST | `{}` | 返回 8 类分类占用（原始视频、下载视频、音频缓存、PPT 图片、OCR 与逐字稿、AI 笔记、本地模型、临时文件）、磁盘剩余与单课占用明细 `perCourse`。 |
| `/api/storage-estimate` | POST | `{ mode, duration, fileSize, keepVideo }` | 任务开始前容量预估与充足性校验。 |
| `/api/storage-clean-temp` | POST | `{}` | 清理无效 `.tmp` / `.part` 临时文件（跳过活跃任务与 `.lock`）。 |
| `/api/storage-clean-cache` | POST | `{ sessionId?, cleanAudio?, cleanSlides? }` | 仅清理可再生缓存（WAV/JPG），绝不删除笔记、逐字稿与任何视频文件。 |
| `/api/storage-set-dir` | POST | `{ videosDir }` | 验证并切换自定义视频保存目录（空字符串恢复默认 `data/videos`）。 |

## 四、状态快照扩展（`POST /api/status` 与 `POST /api/library/session`）

- `POST /api/status` 新增返回：`offlineTasks`（含每阶段真实 `status`、`progress`、`detail` 及下载速度/ETA）、`resourcePolicy`。
- `POST /api/library/session` 新增返回：`media`（仅暴露 `streamUrl`/`fileName`/`available`/`missing`/`lastPositionSec`，不泄露本机完整路径）、`filterReport`、`stageCache`、`ocrItems`、`rawBoards`。
