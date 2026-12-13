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
| GitHub Actions CI 与 Draft Release | 本地构建和媒体审计通过 | 远端工作流未触发，发布前复核同页源码 |
| GPT-6.3 Astra 直接从视频生成笔记（可选 · 默认关闭） | **已实现并验证（合成短视频 + Mock API + 实浏览器验收）** | `tests/test_astra_video.py` + 实浏览器验收；尚未调用真实付费线上 API |

---

## 三、Windows x64 媒体发布复核（2026-12-13）

方案 A 从无补丁源码构建 FFmpeg 8.1.3、PyAV 18.1.1。FFmpeg 发布签名和原始输入 SHA-256 已核实。两次本机构建的 7 个 DLL 与 49 个 PyAV 扩展哈希一致。详见 [第三方告知](../THIRD_PARTY_NOTICES.md)。此前的预编译轮子产物仍禁止分发。

本地 `1.0.0-rc.1` 便携 ZIP 内有 1306 个文件。审计 JSON 的 `dlls` 和 `licenses` 分别记录 23 个 DLL 和 54 份许可文件的路径与 SHA-256。`libraries` 保存直接从 ZIP 所含七个库读取的版本、许可与完整编译参数。avutil 60.26.103、avcodec 62.28.103 和 avformat 62.12.103 均报告 `LGPL version 2.1 or later`。已枚举确认零编码器，无 x264、x265、iconv、独立 GCC 运行库或 OpenCV FFmpeg DLL。Inno Setup 6.7.4 使用与 ZIP 逐文件核对过的目录编译。

| 本地产物 | 字节 | SHA-256 |
| --- | ---: | --- |
| portable.zip | 81966587 | `0eff761ab2691e2252999da0cc690404d3832354a564eab1f421377b2ed5e791` |
| setup.exe | 54114932 | `5e8a9198f4113728cdd35165b3a43b5e9fa9ef2881b3a9215ab01fc47bd82141` |
| third-party-corresponding-source.zip | 16403578 | `4bfac8a97d1099a4d6d6662bd3a1a26c8aefbaa594383f2cf9b5428725184434` |

独立中文含空格目录的 EXE 通过版本、启动及无 Key 离线测试。H.264/AAC MP4 和 VP9/Opus WebM 各解码 55/200 帧，采样 13 次，输出 4 张 JPEG。单声道 16 kHz、16 位 PCM 分别为 20.096 秒和 20.000 秒。MP3、WAV、M4A、AAC、FLAC、OGG 均通过短音频测试。

仅覆盖所测合成样本。未启用 AV1 解码、网络协议和 x86 汇编优化，长课性能及其他编码组合待测。未测试真实课堂、付费 API、远端工作流、签名和安装升级。此归档仅对应媒体栈，NumPy 的 GCC 运行时例外另见其许可文件。发布时需按当次哈希提供同版源码，禁止复用本表校验新构建。

本轮 `unittest discover -s tests` 运行 83 项，82 项通过，1 项仅适用于非 Windows。六个子目录各自复跑也通过（其中 diagnostics、downloads、security 已计在顶层）。去重后共 139 项，138 项通过、1 项跳过。首次 Astra 本地 HTTP 拒绝上传测试遇到 WinError 10053，隔离代理变量后整套重跑通过，未证实根因。`smoke.py` 25 项及合成音轨隔离通过。测试造样环境包含编码器，发行环境独立构建。

### 最终 ZIP 的 avutil 实测值

```text
avutil_license() = LGPL version 2.1 or later
avutil_configuration() = --prefix=../prefix --target-os=mingw32 --arch=x86_64 --cc=clang --cxx=clang++ --ar=llvm-ar --ranlib=llvm-ranlib --nm=llvm-nm --strip=llvm-strip --enable-shared --disable-static --disable-autodetect --disable-programs --disable-doc --disable-debug --disable-x86asm --disable-network --disable-everything --enable-protocol=file --enable-demuxer='mov,matroska,mp3,wav,aac,flac,ogg' --enable-parser='aac,aac_latm,ac3,flac,h264,hevc,mpegaudio,mpeg4video,mpegvideo,opus,vorbis,vp8,vp9,av1' --enable-decoder='h264,hevc,mpeg4,mpeg2video,mjpeg,vp8,vp9,aac,aac_latm,ac3,eac3,alac,flac,mp3,mp3float,mp2,opus,vorbis,pcm_s16le,pcm_s24le,pcm_s32le,pcm_u8,pcm_f32le,pcm_f64le,pcm_alaw,pcm_mulaw' --enable-filter='aresample,aformat,scale,format,buffer,buffersink,abuffer,abuffersink' --extra-ldflags='-Wl,--no-insert-timestamp'
```

### DLL（23）

```text
_internal/VCRUNTIME140.dll
_internal/VCRUNTIME140_1.dll
_internal/avcodec-62.dll
_internal/avdevice-62.dll
_internal/avfilter-11.dll
_internal/avformat-62.dll
_internal/avutil-60.dll
_internal/libcrypto-3.dll
_internal/libffi-8.dll
_internal/libssl-3.dll
_internal/numpy.libs/libscipy_openblas64_-4e39871015dc1470c682dc512497ee22.dll
_internal/numpy.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll
_internal/python3.dll
_internal/python312.dll
_internal/sherpa_onnx/lib/onnxruntime.dll
_internal/sherpa_onnx/lib/sherpa-onnx-c-api.dll
_internal/sherpa_onnx/lib/sherpa-onnx-cxx-api.dll
_internal/sqlite3.dll
_internal/swresample-6.dll
_internal/swscale-9.dll
_internal/tcl86t.dll
_internal/tk86t.dll
_internal/zlib1.dll
```

### 第三方许可文件（54）

```text
THIRD_PARTY_LICENSES/anyio-4.16.0/licenses/LICENSE
THIRD_PARTY_LICENSES/certifi-2026.11.20/licenses/LICENSE
THIRD_PARTY_LICENSES/h11-0.16.0/licenses/LICENSE.txt
THIRD_PARTY_LICENSES/httpcore-1.0.9/licenses/LICENSE.md
THIRD_PARTY_LICENSES/httpx-0.29.0/licenses/LICENSE.md
THIRD_PARTY_LICENSES/idna-3.22/licenses/LICENSE.md
THIRD_PARTY_LICENSES/lxml-6.2.1/licenses/LICENSE.txt
THIRD_PARTY_LICENSES/lxml-6.2.1/licenses/LICENSES.txt
THIRD_PARTY_LICENSES/mss-10.2.0/licenses/LICENSE.txt
THIRD_PARTY_LICENSES/native/FFmpeg-LICENSE.md
THIRD_PARTY_LICENSES/native/GCC-EXCEPTION-3.1.txt
THIRD_PARTY_LICENSES/native/GPL-2.0.txt
THIRD_PARTY_LICENSES/native/GPL-3.0.txt
THIRD_PARTY_LICENSES/native/LGPL-2.1.txt
THIRD_PARTY_LICENSES/native/LLVM.txt
THIRD_PARTY_LICENSES/native/MPL-2.0.txt
THIRD_PARTY_LICENSES/native/MinGW-w64-runtime.txt
THIRD_PARTY_LICENSES/native/ONNXRuntime.txt
THIRD_PARTY_LICENSES/native/OpenSSL.txt
THIRD_PARTY_LICENSES/native/PyAV.txt
THIRD_PARTY_LICENSES/native/Python.txt
THIRD_PARTY_LICENSES/native/Tcl.txt
THIRD_PARTY_LICENSES/native/Tk.txt
THIRD_PARTY_LICENSES/native/libffi.txt
THIRD_PARTY_LICENSES/native/zlib.txt
THIRD_PARTY_LICENSES/npm-katex/LICENSE
THIRD_PARTY_LICENSES/npm-markdown-it/LICENSE
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/LICENSE.txt
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/_core/include/numpy/libdivide/LICENSE.txt
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/_core/src/common/pythoncapi-compat/COPYING
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/_core/src/highway/LICENSE
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/_core/src/multiarray/dragon4_LICENSE.txt
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/_core/src/npysort/x86-simd-sort/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/_core/src/umath/svml/LICENSE
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/fft/pocketfft/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/linalg/lapack_lite/LICENSE.txt
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/ma/LICENSE
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/random/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/random/src/distributions/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/random/src/mt19937/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/random/src/pcg64/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/random/src/philox/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/random/src/sfc64/LICENSE.md
THIRD_PARTY_LICENSES/numpy-2.5.5/licenses/numpy/random/src/splitmix64/LICENSE.md
THIRD_PARTY_LICENSES/opencv-python-headless-4.14.0.94/LICENSE-3RD-PARTY.txt
THIRD_PARTY_LICENSES/opencv-python-headless-4.14.0.94/LICENSE.txt
THIRD_PARTY_LICENSES/pillow-13.0.0/licenses/LICENSE
THIRD_PARTY_LICENSES/pyaudiowpatch-0.2.12.9/licenses/LICENSE.txt
THIRD_PARTY_LICENSES/pyinstaller-6.22.3/licenses/COPYING.txt
THIRD_PARTY_LICENSES/pypdf-7.3.1/licenses/LICENSE
THIRD_PARTY_LICENSES/python-docx-1.2.0/licenses/LICENSE
THIRD_PARTY_LICENSES/sherpa-onnx-1.13.8/licenses/LICENSE
THIRD_PARTY_LICENSES/typing-extensions-4.16.0/licenses/LICENSE
THIRD_PARTY_LICENSES/websockets-16.1.1/licenses/LICENSE
```
