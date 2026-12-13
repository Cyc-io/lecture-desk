# Lecture Desk 正式发布前核查清单（Release Checklist）

> 当前分支 `codex/ffmpeg-lgpl-compliance` 仅完成本地候选版准备，**尚未推送任何分支、未打 Tag、未触发远端工作流、未发布 GitHub Release**。

## 一、代码与安全红线核查

- [x] `git ls-files` 确认不包含 `data/`、`.env`、`config.json`、`*.onnx`、`*.sqlite3`、`*.jsonl`、`*.wav`、`*.mp4`、`browser_profile/`。
- [x] `git diff --check` 零空白/行尾异常。
- [x] `compileall`、`node --check web/app.js`、`node --check replay_companion/player_audio.js`、`pip check` 全部通过。
- [x] `replay_companion/version.py`、`package.json`、EXE `VSVersionInfo`、`packaging/LectureDesk.iss` 与前端界面版本号完全一致（`1.0.0-rc.1`）。
- [x] `THIRD_PARTY_NOTICES.md` 已核对全部 Python/Node/PyInstaller/FFmpeg/KaTeX/SenseVoice 许可边界，未擅自更改 `AGPL-3.0-or-later`；`packaging/build_windows.py` 已自动收集打包库许可文本并剔除未使用的 `opencv_videoio_ffmpeg4140_64.dll`。
- [x] `pack.py` 源码白名单已同步包含 `replay_companion/astra_video.py`，并通过独立解压导入检查。
- [x] 可选「GPT-6.3 Astra 直接从视频生成笔记」默认关闭，逐任务确认已绑定实际文件指纹/大小与目标地址，离线队列不持久化授权标志，原有本地 ASR / OCR / 逐字稿导出与无 Key 离线流程回归通过。

## 二、自动化与独立运行验证

以下包含基线分支的历史验收。此次媒体改造复测范围见 [FINAL_AUDIT](FINAL_AUDIT.md) 第三节。

- [x] 全部单元测试（`tests/` 顶层及全部 6 个子目录套件）+ `smoke.py` + `start.bat --smoke` + `audio_isolation_smoke.py` 全部通过。
- [x] 真实本地 Windows WinRT OCR 与已有 SenseVoice ONNX 模型推理验证通过（未重下模型）。
- [x] `LectureDesk-1.0.0-rc.1-windows-x64-portable.zip` 解压至独立中文含空格临时目录后运行 `--version`、`--smoke-boot` 及实进程 HTTP 诊断体检全部通过。
- [x] 实浏览器 `1440×900`（浅色/深色/2x DPI）、`1366×768`、`480×844` 走查完成并产出脱敏截图，零 JS 异常、零水平溢出。

## 三、正式公开发布前需由维护者人工决定的事项

- [ ] **真实环境冒烟（用户本人操作）**：在本人已授权的真实校园云课堂录播课上跑通一次完整流程（离线解析或实时挂课 + AI 生成 + 提取课件 PDF + 导出）。
- [x] 本地方案 A 已通过。用独立环境从源码构建 PyAV 18.1.1 和 FFmpeg 8.1.3。对最终 ZIP 运行 `packaging/audit_windows.py`，核对 23 个 DLL、54 份许可文件、7 组运行时返回值以及与伴随源码对应的 56 个二进制哈希。旧版 `av.libs` 产物继续禁止分发。
- [ ] **确认版本号与合并策略**：决定先发 `v1.0.0-rc.1` Pre-release（推荐）还是经真实课堂实测后直接升 `v1.0.0`；确认将 `codex/ffmpeg-lgpl-compliance` 合并至目标主分支后再推送并打 Tag。
- [ ] 授权发布后才手动触发 `release.yml`。逐项核对草稿同页的便携包、安装包（如有）、`lecture-desk-source.zip`、`LectureDesk-<version>-third-party-corresponding-source.zip`、审计 JSON 和 `SHA256SUMS.txt`。确认两份源码可同等获取，附件与本次构建完全匹配后再考虑公开。
