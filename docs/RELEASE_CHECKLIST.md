# Lecture Desk 正式发布前核查清单（Release Checklist）

> 当前集成分支 `codex/lecture-release` 已合入 `codex/ffmpeg-lgpl-compliance` 与 `codex/ui-simplify` 并完成本地候选版构建与验收，**尚未推送任何分支、未打/覆盖 Tag、未触发远端工作流、未发布新版 GitHub Release**。

## 一、代码与安全红线核查

- [x] `git ls-files` 确认不包含 `data/`、`.env`、`config.json`、`*.onnx`、`*.sqlite3`、`*.jsonl`、`*.wav`、`*.mp4`、`browser_profile/`。
- [x] `git diff --check` 零空白/行尾异常。
- [x] `compileall`、`node --check web/app.js`、`node --check replay_companion/player_audio.js`、`pip check` 全部通过。
- [x] `replay_companion/version.py`、`package.json`、EXE `VSVersionInfo`、`packaging/LectureDesk.iss` 与前端界面版本号完全一致（`1.0.0-rc.1`）。
- [x] `THIRD_PARTY_NOTICES.md` 已核对全部 Python/Node/PyInstaller/FFmpeg/KaTeX/SenseVoice 许可边界，未擅自更改 `AGPL-3.0-or-later`；`packaging/build_windows.py` 已自动收集打包库许可文本并剔除未使用的 `opencv_videoio_ffmpeg4140_64.dll`。
- [x] `pack.py` 源码白名单已同步包含 `replay_companion/astra_video.py`、`tests/test_astra_video.py` 与 `tests/test_startup_assets.py`，并通过独立解压导入检查。
- [x] 界面精简（4 个侧栏入口、阅读/编辑/导出模式切换、分段式任务入口）与启动加载优化（惰性导入、本地 `/math-fonts/*.woff2` 缓存、后台资料库/OCR 预热）已合并入 `codex/lecture-release`，并解决 `WinError 10053` loopback 早退断连问题（`_drain_small_unread()`）。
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
- [ ] **确认版本号与发布流程**：仓库远端此前已存在指向 `9a09af49d1fd82836fda537f30447bdc05d25f4d` 的 `v1.0.0-rc.1` 源码 Pre-release；建议确认下一发布版本号（例如 `v1.0.0-rc.2` 或经真实课堂实测后升 `v1.0.0`），将 `codex/lecture-release` 合入目标主分支并推送新 Tag。
- [ ] 授权发布后才手动触发 `release.yml`。逐项核对草稿同页的便携包、安装包（如有）、`lecture-desk-source.zip`、`LectureDesk-<version>-third-party-corresponding-source.zip`、审计 JSON 和 `SHA256SUMS.txt`。确认两份源码可同等获取，附件与本次构建完全匹配后再考虑公开。
