# Lecture Desk 综合测试与质量验收报告

- **测试日期**：2026-12-13
- **测试环境**：Windows 10/11 (x64)、Python `3.12.10` (64-bit `.venv`)、Node.js `v24.21.0` / npm `12.2.3`、本机 Edge/Chrome
- **测试工作树**：`C:\Users\cyc\Desktop\lecture-desk-integration`（分支 `codex/lecture-integration`）

---

## 一、自动化测试汇总

| 测试套件 | 执行命令 | 用例数 | 结果 | 说明 |
| :--- | :--- | ---: | :--- | :--- |
| 一键启动脚本冒烟 | `cmd /c start.bat --smoke` | 25 | **PASS** | 涵盖 DPAPI 加密/换地址清空、旧配置迁移、健康监控、存储预警/安全清理、WAV 修复与断点续录、电源引用计数、子进程强杀恢复、MP4/直链导入、AI 分段回退 |
| 端到端统一集成测试 | `python -X utf8 -m unittest -v tests.test_integration` | 4 | **PASS** | 中文数据目录、真实 DPAPI、API 连通测试、模板持久化、真实 Token/费用核算、>100 KB 长篇笔记编辑与搜索、HTTP 409 乐观锁冲突解决、Word/Markdown 导出下载、脱敏诊断 ZIP 泄漏检测、多课零串音互斥与失败关闭、双时间轴倍速/暂停换算 |
| 安全模块测试 | `unittest discover -s tests/security` | 14 | **PASS** (13 passed, 1 platform skip) | 含真实 Windows DPAPI 往返加密、脱敏日志过滤器；跳过的 1 项为 `@skipIf(os.name == "nt")` 非 Windows 平台分支 |
| 模型下载管理测试 | `unittest discover -s tests/downloads` | 14 | **PASS** | SHA-256 校验、Range/If-Range 断点续传、200/206/416、源回退、并发锁、取消控制、离线导入、保护已有模型 |
| 环境诊断与报告测试 | `unittest discover -s tests/diagnostics` | 6 | **PASS** | 源码/打包模式判定、模型完整性、缺依赖中文提示、音频异常兜底、脱敏诊断 ZIP 白名单防泄漏 |
| AI 笔记增强测试 | `unittest discover -s tests/intelligence` | 29 | **PASS** | 6 套内置+自定义模板、否定/排除与强调区分、来源引用与未验证引语拦截、长课分段与分层合并尾部保留、单分段重试、缓存隔离、取消、并发统计 |
| 本地课程库测试 | `unittest tests.library.test_library` | 17 | **PASS** | 中文路径、FTS5 trigram 与无 trigram 降级搜索、连续中文与短词、标签交集、元数据持久化、版本历史与无损恢复、编辑/生成冲突、损坏库隔离重建、并发读写、回收站与二次确认永久删除 |
| 多格式导出测试 | `unittest tests.exporters.test_exporters` | 10 | **PASS** | Markdown/Obsidian 单课与整课 ZIP、Windows 保留文件名与路径穿越拦截、Word 原生 OMML 公式与页眉页码、本机 Edge 无头离线 A4 PDF（含 KaTeX 与降级版校验） |
| Phase 1 音视频/字幕/章节测试 | `python -X utf8 -m unittest -v tests.test_phase1_features` | 9 | **PASS** | 全格式音视频探测、纯音频自动跳过抽帧/OCR 与无 Key 离线、SRT/WebVTT/TXT/MD 导出与双时间轴、AI 附带章节提取校验与本地规则降级、Obsidian 公式规范化 |
| Phase 2 提取课件/参考课件/复习总结/体验打磨测试 | `python -X utf8 -m unittest -v tests.test_phase2_features` | 5 | **PASS** | >8 页提取课件去重/逐步动画完整页/跨章节重现/黑屏与摄像头过滤/可选 PPT 区域裁剪/PDF 比例与体积控制；PDF/PPTX/TXT/MD 课件解析与宏/外链忽略、跳页重复匹配、原始与纠错逐字稿分离、Prompt 注入隔离与最小片段外发；跨课次复习费用预估、增量缓存复用与纯本地离线汇编；人话报错、一键清理缓存、旧版数据兼容、中文路径与 HTTP/UI 端到端验收 |
| Release Candidate 发布前专项验证 | `python -X utf8 -m unittest -v tests.test_release_candidate` | 5 | **PASS** | 统一版本号与安全更新检查（稳定/预发布/恶意链接拦截/离线降级）、便携版 vs 安装版数据目录隔离、单任务失败隔离与并发重入互斥、队列敏感键脱敏、真实本地 Windows WinRT OCR 与已有 SenseVoice ONNX 模型推理、20s 合成长课资源占用压测、首次与重复 `--smoke-boot` 启动验证 |
| 实验性音频隔离冒烟 | `python -X utf8 audio_isolation_smoke.py` | 1 | **PASS** | 双 Chrome Headless 标签页 440 Hz & 880 Hz 合成音轨与 1337 Hz 干扰音 FFT 隔离通过 |
| 独立 Windows 便携版 EXE 脱离源码目录验收 | 解压 `LectureDesk-1.0.0-rc.1-windows-x64-portable.zip` 至中文含空格临时目录运行 `--version` / `--smoke-boot` 及实进程 HTTP 诊断 | 1 | **PASS** | 100% 脱离仓库与 `.venv`，`mode=frozen`、`runtimeMode=portable`、WinRT OCR 可用、离线 KaTeX/markdown-it 资源就绪、便携 `data/` 自动创建 |

**完整自动化测试合计**：**153 项自动化与实进程验证全部通过（152 passed，0 失败，1 项非 Windows 平台条件跳过）**，覆盖 `tests/intelligence` (29)、`tests/library` (17)、`tests/exporters` (10)、`tests/diagnostics` (6)、`tests/downloads` (14)、`tests/security` (14)、`tests/test_integration` (4)、`tests/test_offline_pipeline` (8)、`tests/test_offline_video` (6)、`tests/test_phase1_features` (9)、`tests/test_phase2_features` (5)、`tests/test_release_candidate` (5)、`smoke.py` (25) 与 `audio_isolation_smoke.py` (1)。

---

## 二、语法、依赖与打包/解压启动验收

| 检查项 | 命令 | 结果 |
| :--- | :--- | :--- |
| Python 字节码编译检查 | `python -m compileall -q replay_companion tests smoke.py audio_isolation_smoke.py pack.py` | **PASS** |
| 前端 JS 语法检查 | `node --check web/app.js` | **PASS** |
| 播放器采集 JS 语法检查 | `node --check replay_companion/player_audio.js` | **PASS** |
| Python 依赖一致性检查 | `python -m pip check` | **PASS**（No broken requirements found） |
| 源码白名单打包 | `python -X utf8 pack.py` | **PASS**（生成 `dist/lecture-desk-source.zip`，共 64 个白名单源码文件，无 `.git/`、`data/`、`.venv/`、`node_modules/`、密钥或模型权重） |
| 中文路径解压 + 依赖准备 + 冒烟 + 实进程启动 | 解压至临时 `中文 解压验收目录\lecture-desk` 后执行 `npm ci`、`smoke.py` 及 `python -m replay_companion --headless --home data_中文验收` | **PASS**（HTTP 200 响应 `/`, `/app.js`, `/style.css`, `/math.css`, `/api/init`, `/api/diagnostics`） |

---

## 三、真实浏览器交互与视觉验收

使用独立中文路径 QA 实例（含药代动力学公式/引用/双时间轴/PPT 帧课程、高数长篇复习稿、有机化学未完成录制断点及本地 OpenAI 兼容 Stub），通过真实浏览器完成了全部 9 步交互与视觉检查：

- **控制台报错数**：`0`
- **网络失败请求（4xx/5xx）**：`0`
- **验收覆盖项**：
  1. **工作台（`1440×900` 浅色暖白模式）**：侧栏 45 个线性 SVG 图标、顶部搜索框、`DPAPI 已保护` 状态胶囊、异常恢复横幅、4 项核心指标条、云课堂快速启动、MP4/直链入口、最近课程列表全部渲染清晰。
  2. **多课程录制任务中心**：切换开启「实验性多课独立音轨并行」开关，模式徽章实时切换并显示清晰实验告警与未完成恢复面板。
  3. **课程资料库与中文全文搜索**：输入「半衰期」命中 4 处跨字段结果并高亮 `<mark>` 片段，清除筛选恢复正常列表。
  4. **沉浸式笔记阅读器**：46 个 KaTeX 公式节点完整渲染、左侧 TOC 大纲齐全；点击正文中 `[课堂 2:15 · transcript:0001]` 引用芯片成功高亮并滚动右侧逐字稿，同时显示 `录制 02:15` 与 `原视频 04:30` 双时间轴；PPT 帧画廊（2 张）与重点追踪（明确强调 / 明确排除 / AI 推测三类分离）展示准确。
  5. **编辑、历史版本与多格式导出**：分屏 Markdown + 实时 KaTeX 预览流畅；追加内容并点击保存后版本从 `v1` 升至 `v2`；历史版本列表完整展示；点击「导出 Word (.docx)」真实生成并下载 `109,149` 字节文档。
  6. **设置中心与环境诊断**：点击「测试 API 连通性」返回真实 `16 ms` 连通成功；「运行环境检查」渲染 10 项 PASS + 1 项 WARNING 结构化体检清单。
  7. **首次使用引导**：通过底栏入口打开 4 步引导弹窗并运行实时环境检查，渲染正常且可随时关闭。
  8. **深色模式（`1440×900`）**：一键切换曜石深色模式，阅读器公式、引用芯片、层次边框与字体对比度清晰护眼。
  9. **移动端响应式（`480×844`）**：零水平溢出（`overflows: []`），指标卡自动 2×2 堆叠，侧栏抽屉开关平滑无遮挡。

### 浏览器验收发现的细节问题与即时修复
1. **Windows `SO_REUSEADDR` 端口冲突** -> 已在 `LectureServer` 启用 `SO_EXCLUSIVEADDRUSE` 彻底杜绝双绑定。
2. **导出下载中文文件名兼容性** -> 已完善 `Content-Disposition` 同时提供安全 ASCII `filename` 与 RFC 6266 `filename*=UTF-8''`。
3. **右下角 Toast 短暂遮挡导出记录「再次下载」按钮** -> 已将 Toast 移至右上角 (`top: 64px`) 并支持点击立即关闭。
4. **移动端 `480px` 下单行下拉框轻微折行** -> 已在 `@media (max-width: 640px)` 为 `.inline-bar > .flex-1` 设置整行堆叠。

---

## 四、测试边界声明

本报告的自动化与浏览器验收全部在本地隔离目录与合成/模拟数据下完成，**不代表真实校园云课堂播放器、真实付费模型 API、真实 Windows 桌面 Toast 视觉弹出、真实 WASAPI 音频设备热拔插或真实系统休眠拦截已完成现场验收**。详见 [集成报告](INTEGRATION_REPORT.md) 第四节。
