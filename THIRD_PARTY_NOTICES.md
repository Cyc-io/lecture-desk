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
| Python Runtime (`python312.dll`, `libcrypto-3.dll`, `libssl-3.dll`, `libffi-8.dll`, `sqlite3.dll`, `tcl86t.dll`, `tk86t.dll`, `zlib1.dll`, `VCRUNTIME140*.dll`) | 3.12.10 | PSF-2.0 / Apache-2.0 (OpenSSL 3) / MIT (`libffi`) / Public Domain (`sqlite3`) / Tcl-Tk / Zlib / MSVC Runtime | Standard Python runtime and bundled C runtime libraries. Retain PSF-2.0 & OpenSSL Apache-2.0 notices. |
| `httpx` / `httpcore` / `anyio` / `h11` / `idna` / `certifi` | 0.29.0 / 1.0.9 / 4.16.0 / 0.16.0 / 3.22 / 2026.11.20 | BSD-3-Clause / MIT / **MPL-2.0** (`certifi`) | License texts bundled in `THIRD_PARTY_LICENSES/`. `certifi` 2026.11.20 source: `https://github.com/certifi/python-certifi/tree/2026.11.20`. |
| `numpy` (+ `libscipy_openblas64`, `msvcp140`) | 2.5.5 | BSD-3-Clause (with 0BSD / MIT / Zlib / CC0-1.0 subcomponents) + OpenBLAS BSD-3-Clause | Full NumPy & subcomponent license texts bundled in `THIRD_PARTY_LICENSES/`. |
| `opencv-python-headless` | 4.14.0.94 | MIT (wrapper) + Apache-2.0 (OpenCV) | `LICENSE.txt` & `LICENSE-3RD-PARTY.txt` bundled in `THIRD_PARTY_LICENSES/`. Unused `cv2/opencv_videoio_ffmpeg4140_64.dll` is stripped from Windows binary bundles because Lecture Desk does not use `cv2.VideoCapture`. |
| `av` (PyAV) + bundled `av.libs` FFmpeg & codec DLLs | `av==18.1.1`; `libavutil 60.26.103`, `libavcodec 62.28.103`, `libavformat 62.12.103`, `libavfilter 11.14.103`, `libavdevice 62.3.103`, `libswscale 9.5.103`, `libswresample 6.3.103` | PyAV wrapper: BSD-3-Clause; bundled FFmpeg DLLs report runtime `LGPL version 3 or later` with `--enable-version3 --enable-libx264 --enable-libx265`; bundled `libx264-165.dll` & `libx265.dll`: **GPL-2.0-or-later**; `libiconv-2.dll`: **LGPL-2.1-or-later**; `libgcc_s_seh-1.dll` & `libstdc++-6.dll`: **GPL-3.0-or-later w/ GCC Runtime Library Exception**; permissive codec DLLs (`libdav1d`, `libopus`, `libSvtAv1Enc`, `libvmaf`, `libvpl`, `libvpx`, `libwebp`, `libwebpmux`, `libsharpyuv`, `libwinpthread`, `zlib1`): BSD / MIT / Zlib | **BINARY RELEASE COMPLIANCE GATE (OPEN BLOCKER)**: Because the prebuilt `av==18.1.1` wheel links FFmpeg (`--enable-version3`) with GPL `libx264-165` and `libx265` (effective **GPL-3.0-or-later** binary redistribution obligations, compatible with AGPL-3.0-or-later), public redistribution of the Windows binary ZIP requires: (1) bundling verbatim **GPL-3.0**, **LGPL-3.0**, **GPL-2.0**, and **LGPL-2.1** license texts, AND (2) providing exact **Corresponding Source** (pinned source archives + build scripts/patches matching the exact `av==18.1.1` `cibw` FFmpeg/x264/x265/libiconv/GCC build — generic upstream repo homepages are insufficient), OR replacing the bundled `av` wheel with an LGPL-only / pinned-source build whose corresponding source archive is published alongside the binary. |
| `sherpa-onnx` / `sherpa-onnx-core` (`onnxruntime.dll`) | 1.13.8 | Apache-2.0 (`sherpa-onnx`) + MIT (`onnxruntime`) | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `mss` | 10.2.0 | MIT | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `PyAudioWPatch` | 0.2.12.9 | **Apache-2.0** (PortAudio MIT-like) | Windows WASAPI loopback audio capture. `LICENSE.txt` bundled in `THIRD_PARTY_LICENSES/`. |
| `websockets` | 16.1.1 | BSD-3-Clause | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `python-docx` + `lxml` | 1.2.0 / 6.2.1 | MIT / BSD-3-Clause | License texts bundled in `THIRD_PARTY_LICENSES/`. |
| `Pillow` | 13.0.0 | MIT-CMU | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `pypdf` | 7.3.1 | BSD-3-Clause | Pure-Python PDF text parser. License text bundled in `THIRD_PARTY_LICENSES/`. |
| `PyInstaller` (bootloader) | 6.22.3 | GPL-2.0-or-later **with PyInstaller Bootloader Exception** | `COPYING.txt` bundled in `THIRD_PARTY_LICENSES/`. Bootloader exception permits distributing frozen executables under AGPL-3.0-or-later. |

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

## 5. Source Code Offer & Binary Compliance Status

Full corresponding source code for Lecture Desk itself is available at:
https://github.com/Cyc-io/lecture-desk

For bundled PyAV/FFmpeg (`av==18.1.1`) binary DLLs (`avutil-60` / `avcodec-62` / `avformat-62` / `libx264-165` / `libx265` / `libiconv-2`), upstream build scripts live at `https://github.com/PyAV-Org/PyAV` and `https://github.com/PyAV-Org/PyAV-ffmpeg`; however, **generic upstream repository links alone do NOT fulfill GPL-3.0 §6 / LGPL-3.0 §4 Corresponding Source obligations**. Before publicly distributing Windows standalone binaries containing those DLLs, attach or host the pinned exact Corresponding Source archives + verbatim GPL-3.0 / LGPL-3.0 / LGPL-2.1 license texts, or rebuild `av` against an LGPL-only / pinned-source FFmpeg artifact.
