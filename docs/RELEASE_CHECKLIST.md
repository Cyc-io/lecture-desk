# Lecture Desk 正式发布前核查清单（Release Checklist）

> 当前分支 `codex/lecture-release` 仅完成本地候选版准备，**尚未推送任何分支、未打 Tag、未触发远端工作流、未发布 GitHub Release**。

## 一、代码与安全红线核查

- [x] `git ls-files` 确认不包含 `data/`、`.env`、`config.json`、`*.onnx`、`*.sqlite3`、`*.jsonl`、`*.wav`、`*.mp4`、`browser_profile/`。
- [x] `git diff --check` 零空白/行尾异常。
- [x] `compileall`、`node --check web/app.js`、`node --check replay_companion/player_audio.js`、`pip check` 全部通过。
- [x] `replay_companion/version.py`、`package.json`、EXE `VSVersionInfo`、`packaging/LectureDesk.iss` 与前端界面版本号完全一致（`1.0.0-rc.1`）。
- [x] `THIRD_PARTY_NOTICES.md` 已核对全部 Python/Node/PyInstaller/FFmpeg/KaTeX/SenseVoice 许可边界，未擅自更改 `AGPL-3.0-or-later`；`packaging/build_windows.py` 已自动收集打包库许可文本并剔除未使用的 `opencv_videoio_ffmpeg4140_64.dll`。
- [x] `pack.py` 源码白名单已同步包含 `replay_companion/astra_video.py`，并通过独立解压导入检查。
- [x] 可选「GPT-6.3 Astra 直接从视频生成笔记」默认关闭，逐任务确认已绑定实际文件指纹/大小与目标地址，离线队列不持久化授权标志，原有本地 ASR / OCR / 逐字稿导出与无 Key 离线流程回归通过。

## 二、自动化与独立运行验证

- [x] 全部单元测试（`tests/` 顶层及全部 6 个子目录套件）+ `smoke.py` + `start.bat --smoke` + `audio_isolation_smoke.py` 全部通过。
- [x] 真实本地 Windows WinRT OCR 与已有 SenseVoice ONNX 模型推理验证通过（未重下模型）。
- [x] `LectureDesk-1.0.0-rc.1-windows-x64-portable.zip` 解压至独立中文含空格临时目录后运行 `--version`、`--smoke-boot` 及实进程 HTTP 诊断体检全部通过。
- [x] 实浏览器 `1440×900`（浅色/深色/2x DPI）、`1366×768`、`480×844` 走查完成并产出脱敏截图，零 JS 异常、零水平溢出。

## 三、正式公开发布前需由维护者人工决定的事项

- [ ] **真实环境冒烟（用户本人操作）**：在本人已授权的真实校园云课堂录播课上跑通一次完整流程（离线解析或实时挂课 + AI 生成 + 提取课件 PDF + 导出）。
- [ ] **PyAV/FFmpeg 二进制分发许可阻塞（OPEN BLOCKER）**：实查 `av==18.1.1` 内置 `av.libs/` 显示 FFmpeg 运行时许可为 `LGPL version 3 or later` 且编译配置含 `--enable-version3 --enable-libx264 --enable-libx265`，同时捆绑了 `libx264-165.dll`/`libx265.dll`（GPL-2.0+）与 `libiconv-2.dll`（LGPL-2.1+）。公开发布 Windows 便携 ZIP / 安装包前，必须补齐 GPL-3.0 / LGPL-3.0 / GPL-2.0 / LGPL-2.1 全文并提供与打包 DLL 精确匹配的 Corresponding Source 归档（或改用 LGPL-only / 固定源码归档构建的 PyAV/FFmpeg）。未闭合前请勿公开分发 Windows 二进制包。
- [ ] **确认版本号与合并策略**：决定先发 `v1.0.0-rc.1` Pre-release（推荐）还是经真实课堂实测后直接升 `v1.0.0`；确认将 `codex/lecture-release` 合并至目标主分支后再推送并打 Tag。
- [ ] **审阅 Draft Release**：推送 Tag 触发 `.github/workflows/release.yml` 自动生成 Draft Release（含 portable ZIP、Inno Setup `setup.exe`、source ZIP 与 `SHA256SUMS.txt`）后，人工核对附件与校验值再点击 Publish。
