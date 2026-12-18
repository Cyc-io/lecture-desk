# Changelog

All notable changes to **Lecture Desk** are documented in this file.
Versioning follows [Semantic Versioning](https://semver.org/).

## [1.2.2](https://github.com/Cyc-io/lecture-desk/releases/tag/v1.2.2) - 2026-12-18 (UTC)

- 阅读页和视频库共用播放控件，全屏时可在侧边查看关联笔记。左右方向键分别回退和快进 5 秒，长按右键临时使用 3 倍速，松开恢复之前的倍速。
- 视频库支持按搜索结果全选并删除视频，保留课程笔记、逐字稿和 PPT。回收站、任务记录、课表规则、自定义模板和音频缓存支持批量清理。
- Windows 版隐藏启动命令窗口，修复桌面窗口加载问题并使用拾课图标。
- [Windows CI](https://github.com/Cyc-io/lecture-desk/actions/runs/50203586091) 通过。安装升级及 PDF 导出的验证范围见[已知限制](docs/KNOWN_ISSUES.md)。

## [1.2.1](https://github.com/Cyc-io/lecture-desk/releases/tag/v1.2.1) - 2026-12-17 (UTC)

- 云课堂支持批量选择课次和仅下载 MP4，下载后可在视频库管理。读取课程前会尝试恢复最小化的学校浏览器窗口。
- 支持并行语音转写，优先选择 PPT 视角，过滤低质量 OCR 章节标题，可导出每页一张截图的 PPTX。
- 移除整段视频直传和自定义处理时间段入口。
- [Windows CI](https://github.com/Cyc-io/lecture-desk/actions/runs/50096527642) 通过。真实校园长课和付费模型端到端流程仍待验证。

## [1.0.0-rc.1] - 2026-12-13 (Release Candidate)

### Added
- **Windows 独立客户端打包（Portable ZIP + Inno Setup 脚本）**：基于 PyInstaller `onedir` 打包 `LectureDesk.exe`，内嵌 Python 3.12 运行时、OpenCV、PyAV、sherpa-onnx、KaTeX 与 markdown-it 离线资源，支持免环境解压双击即用；区分便携版（`<exe_dir>/data`）与安装版（`%LOCALAPPDATA%\LectureDesk\data`）目录，升级不覆盖用户资料。
- **统一版本管理与安全更新检查**：集中维护 `replay_companion/version.py`，界面显示版本号与运行模式，新增只读 GitHub Releases 更新检查（区分稳定版/预发布版、支持启动可选检查、离线自动降级、绝不自动执行远程安装程序）。
- **自动还原课堂 PPT（「提取课件」，视频画面整理版）**：复用已有高清关键帧与 OCR 突破 8 张上限，支持去重、逐步动画完整页与板书保留、跨章节重现、默认整帧去重与可选保守 PPT 区域自动裁剪、页面预览移除/恢复，以及纯课件 PDF（原比例、长边 ≤ 1600px、JPEG 85）与课件+课堂讲解 PDF 双模式导出。
- **上传原始参考课件辅助理解**：支持 PDF（`pypdf`）、PPTX（零 Office 依赖纯标准库解析，忽略宏与外链）、TXT、Markdown；支持跳页/重复讲解页码匹配（纯音频可用）、专业术语保守纠错（原始逐字稿与纠错结果分离保留）、Prompt 注入隔离与默认仅发送相关片段。
- **跨课次合并与期末复习总结**：资料库多选同课课次生成 8 栏目期末复习资料，生成前预估请求数/Token/费用、持久化增量缓存复用、支持纯本地离线汇编，绝不覆盖原始课次笔记。
- **统一音视频导入、字幕导出与自动章节划分**：支持拖拽/批量导入 MP4/MP3/WAV/M4A/AAC/FLAC/OGG，纯音频自动跳过抽帧/OCR 与无 Key 离线可用；导出 SRT/WebVTT/TXT/时间戳 Markdown；支持规则与 AI 自动章节及手工编辑。
- **离线高速解析架构**：音频独立解码与 HTTP Range 按需读取、稀疏关键帧 PPT 采样、Windows WinRT 本地 OCR、多机位识别与偏移对齐、自定义处理区间、非破坏性内容过滤、8 阶段缓存复用、本地视频 Range 联动阅读器、资源策略与独立 8 类存储管理。
- **安全存储与诊断体验打磨**：Windows DPAPI API Key 保护、人话中文报错翻译、顶栏「更多」菜单一键导出脱敏诊断日志与一键清理缓存、长视频中间缓存自动清理。
- **GitHub Actions CI 与 Draft Release 自动化工作流**及完整开源合规文档（`THIRD_PARTY_NOTICES.md`、`SECURITY.md`、`CONTRIBUTING.md`）。

### Fixed
- 修复 PyInstaller 冻结模式下静态资源路径、`node_modules` KaTeX 路径、`player_audio.js` 加载及 `--region-picker` 框选子进程调用问题。
- 修复同一课程 `sessionId` 重复入队离线任务的并发竞态，并在 `offline_queue.json` 持久化前过滤敏感密钥字段。
- 修复 `exporters/pdf.py` 在缺失 KaTeX 时的降级路径兼容与 `EnvironmentDoctor` 对 `pypdf` 及冻结资源包的体检覆盖。
- 修复 `slide_deck.py` 逐步动画合并与摄像头画面过滤阈值边界。

## [0.1.0-beta.1] - 2026-12-12

- 首个公开预发布体验版：本地 SenseVoice 语音转写、专用浏览器云课堂后台挂课、基础复习笔记生成与桌面框选录制。
