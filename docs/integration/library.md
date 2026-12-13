# Lecture Desk 本地笔记库与导出接入指南

本模块基于 `db7461a17583c53066c855128fb80742f29a6e3c`。对外入口为 `replay_companion.library` 和 `replay_companion.exporters`。当前分支仅提供 Python 服务、测试和本文档。引擎、HTTP 路由、前端及打包清单由总控接入。

## 接入顺序

1. 安装 `python -m pip install -r requirements-library.txt`。索引、搜索和历史只依赖标准库。导出用 Pillow 校验并重编码图片，Word 另用 python-docx。PDF 使用本机 Edge 或 Chrome。执行项目现有的 `npm ci` 可准备离线 KaTeX、字体及 markdown-it。打包时把两个 Python 包、依赖清单和上述静态资源加入白名单，保留项目相对路径。不要打包笔记、索引、浏览器配置和测试样例。
2. 用引擎的 `root` 初始化单例，指向 `data/notes` 这一级。首次启动和每次录制、转写或外部写入结束后，在后台执行 `scan()`。扫描不调用模型，不改写历史 JSON、音频或图片。
3. 将列表和搜索切换到库接口。旧版目录遍历不会识别软删除。接入生成流程时统一走下文的版本校验，停用直接写 `note.json` 的旧路径。
4. 在本地服务层校验操作权限、课程归属、请求体和目标目录，按下表映射路由。先用临时模拟数据跑通导入、生成冲突、回收站和导出，再接入真实资料。永久删除只由明确的用户操作触发。

```python
from replay_companion.library import Library, NoteConflict
from replay_companion.exporters import export_docx, export_pdf, export_markdown_session, export_markdown_course

library = Library(engine.root)
stats = library.scan()  # indexed / unchanged / errors
hits = library.search("随机变量", course="概率论", tags=["期末"], start="2026-09-01")
```

### 生成和编辑的写入顺序

稳定版 `engine.py` 的 `generate` 末尾直接保存 JSON。集成时在耗时任务开始前取快照，模型返回后用原快照的 revision 交给库写入。**不要先调用旧版 save 再检查冲突，也不要在发生冲突时自动换成最新 revision 重试。** 自动生成和手动生成都需要同一处理。

```python
state = library.note_state(session_id)
base = library.before_generation(session_id, state["revision"])
# 此处由引擎完成转写、选图和生成，在内存中得到 report、frames、transcript、warning
try:
    saved = library.save_generated_note(
        session_id, report, expected_revision=base["revision"],
        frames=frames, transcript=transcript, warning=warning,
    )
except NoteConflict as conflict:
    # 在本地界面保留生成结果和编辑稿，显示差异，交给用户选择
    raise
```

手动保存调用 `save_note(sid, markdown, expected_revision=revision)`，参数取自打开编辑器时的 `note_state`。返回 `markdown / revision / version`。额外生成字段只在生成接口显式传入时更新。版本记录仅包含 Markdown，恢复旧版不会回滚音频、课件和逐字稿。revision 是 Markdown 的 SHA-256，相同内容视作同一稿，不检测纯元数据变更。并发保护覆盖通过同一 SQLite 文件写入的库实例。绕过接口的外部进程仍可能在最后检查和替换间写入文件。

## 文件、索引与恢复

- 目录名须为 32 位十六进制 session ID，并与 `session.json` 的 `sessionId` 一致。读取 `course / createdAt / duration / source` 和可选学期、教师、周次、节次等字段。录制时长单位为秒。兼容旧版字符串笔记和 `markdown / content` 字段。当前正文以 `note.json.report` 为准，逐字稿优先读 `note.transcript`，缺失或为空时读 `transcript.json`。时间格式支持 `[21.45s] 文字` 及带 `timestampMs` 等字段的对象。
- SQLite 默认文件为根目录下的 `.lecture-library.sqlite3`。可用构造参数 `database_path` 指定独立路径，一个库对应一个资料根。WAL、独立连接、15 秒忙等待、实例写锁与 `BEGIN IMMEDIATE` 配合使用。不要在活跃录制或并发访问期间手动替换数据库。
- 增量扫描按 session、note、transcript、reference 内容哈希和音频存在状态判断是否重建该节课的索引。文件未变化时跳过解析和全文重建，仍需读文件计算哈希。资料缺失会标记 `missing_files`，列表可展示离线提示。坏 JSON 计入 errors，保留先前索引，处理原文件后重扫。
- 笔记保存先在事务中准备历史和搜索数据，再在同目录写临时 JSON、flush、fsync、原子替换并提交数据库。两者没有跨介质事务。若替换后提交中断，下次扫描以 JSON 对账，未提交的版本信息可能不全。文件损坏时拒绝静默覆盖。
- `rebuild_index()` 对健康库强制重扫，保留历史和管理字段。启动检测到损坏时隔离数据库及残余 WAL/SHM 到同目录的 `.corrupt-时间戳` 文件，再从 JSON 重建。锁冲突、权限错误和过高的 schema 版本直接报错。**没有可用备份时，单靠 JSON 无法找回仅存库中的旧版本、标签覆盖、收藏、回收站状态。** 备份应同时保留资料目录和 SQLite 一致性快照，可用 sqlite3 的 backup API。隔离库含私有数据，应只在本机妥善保管。

### Schema

通过 `PRAGMA user_version` 管理迁移。v1 建主表、历史和搜索文档，v2 增加缺失标记和标签关系，v3 记录哪些管理字段由用户修改。迁移旧库时保留原管理值并要求重扫。

| 表 | 用途 |
| --- | --- |
| sessions | 以 session_id 为主键。保存课程、录制时间、时长、来源、学期、教师、周次、节次、标签 JSON、收藏、当前版本与摘要、路径、签名、缺失及软删除状态。note_status 取 empty、recorded、transcribed、ready，由素材推断。生成中和错误状态由引擎另行提供。 |
| managed_fields 列 | 记录用户覆盖的字段名。后续扫描这些值以 SQLite 为准，其余字段从 JSON 更新。 |
| session_tags | 每课每个大小写折叠标签一条，供精确过滤，与 sessions.tags_json 在同一事务更新。 |
| note_versions | 联合主键 session_id、version。记录正文、时间、来源、revision。扫描导入首版，编辑或恢复写新版本，连续相同正文去重。 |
| search_docs | 每个来源片段存原文、折叠文本、位置和秒数，外键随课程删除。 |
| search_fts | 可选 FTS5 trigram，rowid 对应 search_docs.doc_id。缺少 tokenizer 时用 instr，fts_dirty 表提示恢复 FTS 环境后重新同步。 |

## 建议的本地 API

以下路由是集成建议，未在本分支注册。服务层应只返回界面需要的字段，不直接暴露内部目录、完整原始对象、数据库路径或异常堆栈。错误可将 `SessionNotFound` 映射为 404，`NoteConflict` 映射为 409 并附当前 revision，非法输入映射为 400。

| 路由 | Python 调用 |
| --- | --- |
| GET /library/sessions | list_sessions(course=None, include_deleted=False)，按录制时间倒序 |
| GET /library/sessions/{sid} | get_session(sid)，详情含 note 和 transcript |
| PATCH /library/sessions/{sid} | update_metadata(sid, teacher=..., semester=..., week=..., section=..., tags=..., favorite=...)，按需传字段 |
| GET /library/search | search(query, course=..., start=..., end=..., tags=..., session_id=..., fields=..., limit=...) |
| GET、PUT /library/sessions/{sid}/note | note_state(sid)、save_note(sid, markdown, expected_revision=...) |
| GET /library/sessions/{sid}/versions | list_versions(sid)，详情用 get_version(sid, version) |
| POST /library/sessions/{sid}/versions/{n}/restore | restore_version(sid, n, expected_revision=...) |
| DELETE /library/sessions/{sid} | soft_delete(sid)，不动原文件 |
| GET /library/trash | list_trash() |
| POST /library/trash/{sid}/restore | restore_session(sid) |
| DELETE /library/trash/{sid} | 仅用户二次确认后调用 purge_session(sid, confirmed=True)，删除整节课目录及关联记录，无法撤销 |
| POST /library/scan、/library/rebuild | scan()、rebuild_index()，后台运行 |
| POST /library/export | 选择下列导出函数，将输出位置绑定到用户选择的本地目录。不能把客户端参数直接传给 browser 或数据库路径。 |

搜索按字面子串匹配。三字以上优先用 trigram，短词和无 FTS 环境使用折叠文本的 instr。支持 course、teacher、note、transcript、ocr、tag 六类来源，OCR 读取 `note.ocr / ocrResults / ocr_results` 及 `reference.txt`，本模块不执行识别。课程过滤按包含匹配，多个标签取交集，时间按同一时区 ISO 文本比较，日期形式结束值含当日。每节每个来源取第一处，最多返回 200 条。结果有 `sessionId / course / teacher / recordedAt / field / snippet / location / timestamp`，无法定位的时间为 null。前端用文本节点展示摘要。

## 导出与限制

所有函数返回实际输出的 Path。现有目标不覆盖，冲突时加序号。导出只取指定元数据、笔记正文、逐字稿及允许的本地图片，不复制配置、警告、数据库、音频或浏览器资料。若正文或截图本身包含敏感信息，导出不会自动识别并涂抹，分享前需检查。

- `export_markdown_session(library, sid, destination)` 导出 note.md 和 assets。整门课用 `export_markdown_course(library, course, destination)`，按课名精确匹配，跨学期同名课程会一起导出。包含 index.md、sessions 和 attachments。两者均可传 `include_front_matter=False` 或 `zip_bundle=True`。图片走相对路径，保留 TeX。解压后可作为 Obsidian 目录打开。仅支持常规 Markdown 图片写法，路径中的空格可用 %20。
- 图片优先选用 `frames[].jpegBase64 / timestampMs`，无帧时查找 `board-毫秒.jpg`。只处理课内本地栅格图，拒绝路径穿越及重定向。单图限制 10 MiB 和 2400 万像素，重编码为 JPEG 去除元数据，动图仅首帧。
- `export_docx(library, sid, destination)` 生成 A4 Word，支持分级标题、简单列表、表格、独立行图片、图片时间、页眉和页码。常用分式、根式、上下标和部分希腊字母转 OMML。无法转换时标注并保留 LaTeX。复杂嵌套 Markdown 和超长公式可能需要手动排版。
- `export_pdf(library, sid, destination, timeout=120)` 用独立临时配置的无头浏览器打印 A4。禁用 HTML、自动链接和外部图片渲染，KaTeX trust 关闭，CSP 限制资源。无本地 JS 包时使用静态排版并明确标注未渲染公式。浏览器不可用时报告错误，不上传资料。超宽表格、超长公式、单项超过一页的内容仍可能溢出。Chromium 和目标卷各有路径长度限制。

## 验收记录

2026-12-13 在 Windows 上使用临时生成的模拟课程，Python 3.12.14、SQLite 3.53.1、python-docx 1.2.0、Pillow 13.0.0，PDF 测试另用 pypdf 6.21.4。本地 npm 离线缓存按锁文件安装到临时目录，测试用 `LECTURE_TEST_MODULES` 指向对应 node_modules，产品代码仅查找项目目录。复现时在项目根按正常方式备齐依赖和 JS 资源即可。

```powershell
python -m pip install -r requirements-library.txt pypdf
npm ci
python -m unittest -v tests.library.test_library tests.exporters.test_exporters
python -m tests.exporters.sample "$env:TEMP\lecture-library-samples"
```

- 27 项通过，0 跳过。17 项库测试涵盖旧 JSON、连续中文、短词、过滤、迁移、模拟缺少 trigram、损坏重建、版本、生成冲突、写入失败、回收站、并发读写。10 项导出测试涵盖同名并发、跨目录图片、长路径、ZIP、错误清理、DOCX 内部结构和实际浏览器打印。
- 使用真实 Microsoft Word 只读打开模拟课程 DOCX，识别出两处可编辑公式、一张表、一张图。使用本机 Edge 分别打印 KaTeX 版和缺依赖降级版。将 Word 打印结果和最终 Edge PDF 各两页光栅化逐页查看，确认中文、表格、分式、图片及时间说明正常，Word 页眉页码正常。
- 未访问真实课堂资料，未调用付费模型，未验证完整桌面端、打包产物、其他操作系统和实际录制流程。此记录只覆盖独立模块。
