# Third-Party Software Notices & License Compliance

Lecture Desk itself is licensed under **AGPL-3.0-or-later** (see [LICENSE](LICENSE)).

This document distinguishes between:
1. **Source distribution** (Git repository & `lecture-desk-source.zip`),
2. **Windows standalone binary distribution** (`LectureDesk-<version>-windows-x64-portable.zip` / `setup.exe`), and
3. **Optional runtime model weights** (downloaded separately by the user at first run, never bundled in release archives).

---

## 1. Python Runtime & Libraries (Bundled in Windows Standalone Binaries)

| Component | Installed Version | License | Notes / Redistribution Obligations |
| :--- | :--- | :--- | :--- |
| Python Runtime | 3.12.x | PSF-2.0 | Standard Python Software Foundation License. |
| `httpx` / `httpcore` / `anyio` / `h11` / `idna` / `certifi` | 0.29.x | BSD-3-Clause / MIT / MPL-2.0 (`certifi`) | Permissive / MPL-2.0 (`certifi` CA bundle). |
| `numpy` | 2.5.x | BSD-3-Clause | Permissive; retain copyright notice. |
| `opencv-python-headless` | 4.14.x | Apache-2.0 | Permissive; retain Apache-2.0 notice. Contains bundled OpenCV native libraries. |
| `av` (PyAV) + bundled FFmpeg libraries | 18.1.x | PyAV: BSD-3-Clause; bundled FFmpeg DLLs: **LGPL-2.1-or-later** (or GPL depending on upstream wheel build flags) | **Release-check item**: Binary wheels of `av` ship prebuilt FFmpeg shared libraries (`avcodec`, `avformat`, `avutil`, `swresample`, `swscale`). LGPL-2.1 requires retaining FFmpeg license/copyright notices and linking dynamically (satisfied by PyInstaller `onedir` DLL layout) plus providing upstream FFmpeg source offer / link (`https://github.com/PyAV-Org/PyAV-ffmpeg`). Verify exact wheel license metadata (`--enable-gpl` vs LGPL) before commercial/public redistribution; AGPL-3.0-or-later is compatible with LGPL-2.1+ and GPL-3.0+. |
| `sherpa-onnx` / `sherpa-onnx-core` | 1.13.x | Apache-2.0 (with ONNX Runtime MIT) | Permissive; retain Apache-2.0 & ONNX Runtime MIT notices. |
| `mss` | 10.2.x | MIT | Permissive. |
| `PyAudioWPatch` | 0.2.12.x | MIT (PortAudio MIT-like) | Windows WASAPI loopback audio capture. |
| `websockets` | 16.1.x | BSD-3-Clause | Permissive. |
| `python-docx` + `lxml` | 1.2.x / 6.2.x | MIT / BSD-3-Clause | Permissive. |
| `Pillow` | 13.0.x | MIT-CMU | Permissive; bundles zlib/libjpeg-turbo/libpng permissive libs. |
| `pypdf` | 7.3.x | BSD-3-Clause | Pure-Python PDF text parser for reference courseware. |
| `PyInstaller` (bootloader) | 6.22.x | GPL-2.0-or-later **with PyInstaller Bootloader Exception** | Bootloader exception permits distributing frozen executables under compatible licenses (including AGPL-3.0-or-later). |

---

## 2. Frontend Assets & Fonts (Bundled Offline)

| Component | Version | License | Notes |
| :--- | :--- | :--- | :--- |
| `katex` (JS, CSS & KaTeX WOFF2 math fonts) | 0.19.1 | MIT (KaTeX) + SIL OFL 1.1 (KaTeX fonts) | Bundled locally under `node_modules/katex/dist/` for 100% offline math rendering. Retain OFL / MIT notices. |
| `markdown-it` | 15.0.3 | MIT | Bundled locally under `node_modules/markdown-it/dist/browser/`. |
| Custom SVG UI Icons & App Logo | — | AGPL-3.0-or-later | Original inline SVG icons and Pillow-generated `lecture-desk.ico` authored for Lecture Desk. |

---

## 3. System Components & Installer (Not Redistributed / Optional)

| Component | License | Notes |
| :--- | :--- | :--- |
| Windows WinRT OCR (`Windows.Media.Ocr`) | Microsoft Windows OS Component | Invoked at runtime via system PowerShell on Windows 10/11; no Microsoft binaries are redistributed. |
| Microsoft Edge / Google Chrome | Proprietary (User-installed) | Invoked locally for CDP browser capture & headless PDF export; never bundled. |
| Inno Setup 6 (`ISCC.exe`) | Inno Setup License (permissive modified zlib/BSD-style) | Optional build-time Windows installer compiler; permits free open-source distribution of generated installers. |

---

## 4. Runtime AI Models (NOT Bundled in Releases)

Lecture Desk **never bundles model weights** into source archives or Windows installers. Models are downloaded by the user on demand (or imported offline) with strict SHA-256 verification:

- **SenseVoice Small INT8 ONNX (`model.int8.onnx` & `tokens.txt`)**:
  - Upstream model: FunAudioLLM / SenseVoice (`FunAudioLLM/SenseVoice`) exported by `k2-fsa/sherpa-onnx` (`csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`).
  - Upstream license: FunAudioLLM SenseVoice Model License (Apache-2.0-based model weights + FunAudioLLM model terms — review upstream model card on Hugging Face before redistributing weights directly). Because Lecture Desk does NOT redistribute model weights, users obtain them directly from the verified upstream source.

---

## 5. Source Code Offer

Full corresponding source code for Lecture Desk is available at:
https://github.com/Cyc-io/lecture-desk

For bundled PyAV/FFmpeg wheel build scripts and upstream FFmpeg source:
https://github.com/PyAV-Org/PyAV and https://github.com/PyAV-Org/PyAV-ffmpeg
