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
| `numpy` (+ `libscipy_openblas64`, `msvcp140`) | 2.5.5 | NumPy / OpenBLAS BSD, LAPACK BSD, statically linked libgfortran GPL-3.0-or-later WITH GCC-exception-3.1, MSVC runtime | See NumPy's own `licenses/LICENSE.txt` and `native/GPL-3.0.txt`, `native/GCC-EXCEPTION-3.1.txt`. The GCC runtime notice concerns OpenBLAS. |
| `opencv-python-headless` | 4.14.0.94 | MIT (wrapper) + Apache-2.0 (OpenCV) | `LICENSE.txt` & `LICENSE-3RD-PARTY.txt` bundled in `THIRD_PARTY_LICENSES/`. Unused `cv2/opencv_videoio_ffmpeg4140_64.dll` is stripped from Windows binary bundles because Lecture Desk does not use `cv2.VideoCapture`. |
| PyAV | 18.1.1 | BSD-3-Clause | Built from the original PyPI sdist, including the generated C sources. See `native/PyAV.txt`. The precompiled PyPI wheel is used only by the separate test environment. |
| FFmpeg | 8.1.3 | **LGPL-2.1-or-later** | Seven replaceable DLLs under `_internal/`. No encoders, GPL features, external codecs, libiconv, nonfree components or network protocols enabled. See `native/LGPL-2.1.txt` and `native/FFmpeg-LICENSE.md`. |
| LLVM-MinGW | 20261202 UCRT x86_64 | LLVM with LLVM exceptions and MinGW-w64 runtime notices | `native/LLVM.txt` and `native/MinGW-w64-runtime.txt`. The build tools are separate from the application. |
| `sherpa-onnx` / `sherpa-onnx-core` (`onnxruntime.dll`) | 1.13.8 | Apache-2.0 (`sherpa-onnx`) + MIT (`onnxruntime`) | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `mss` | 10.2.0 | MIT | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `PyAudioWPatch` | 0.2.12.9 | **Apache-2.0** (PortAudio MIT-like) | Windows WASAPI loopback audio capture. `LICENSE.txt` bundled in `THIRD_PARTY_LICENSES/`. |
| `websockets` | 16.1.1 | BSD-3-Clause | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `python-docx` + `lxml` | 1.2.0 / 6.2.1 | MIT / BSD-3-Clause | License texts bundled in `THIRD_PARTY_LICENSES/`. |
| `Pillow` | 13.0.0 | MIT-CMU | License text bundled in `THIRD_PARTY_LICENSES/`. |
| `pypdf` | 7.3.1 | BSD-3-Clause | Pure-Python PDF text parser. License text bundled in `THIRD_PARTY_LICENSES/`. |
| `PyInstaller` (bootloader) | 6.22.3 | GPL-2.0-or-later **with PyInstaller Bootloader Exception** | `COPYING.txt` bundled in `THIRD_PARTY_LICENSES/`. Bootloader exception permits distributing frozen executables under AGPL-3.0-or-later. |
| `pywebview` (+ `bottle`, `proxy_tools`) | 6.2.1 / 0.13.5 / 0.1.0 | BSD-3-Clause / MIT | Native Windows Edge WebView2 desktop window container. License texts for `pywebview` & `bottle` bundled in `THIRD_PARTY_LICENSES/`. |
| `pythonnet` / `clr_loader` / `cffi` / `pycparser` (+ `WebView2Loader.dll`) | 3.2.1 / 0.3.1 / 2.1.1 / 3.12 | MIT / MIT-0 / BSD-3-Clause / Microsoft Edge WebView2 SDK redistributable | Bridges `pywebview` to Windows Edge WebView2 (`x64`). Package license texts bundled in `THIRD_PARTY_LICENSES/`. |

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

## 5. Matching source and replacement instructions

Lecture Desk uses FFmpeg under the GNU Lesser General Public License, version 2.1 or later. This software is based in part on the work of the Independent JPEG Group. No changes were made to the FFmpeg or PyAV source files. Both libraries are supplied without warranty. Full notices are installed in `THIRD_PARTY_LICENSES/`. The PyInstaller bootloader exception is in `pyinstaller-6.22.3/licenses/COPYING.txt` with the GPL v2 text also in `native/GPL-2.0.txt`.

For each binary distribution provide the following downloads together, under the same access conditions, at the release location. Keep them available as long as the binaries are offered.

- `lecture-desk-source.zip` contains the matching application source and packaging scripts.
- `LectureDesk-<version>-third-party-corresponding-source.zip` contains the original `ffmpeg-8.1.3.tar.xz` (SHA-256 `7138d28c96d9d3e3af4ee3d8cad72741f8ffb40da90c1112235dea3ecd3178a3`), detached signature and key, `av-18.1.1.tar.gz` (SHA-256 `2e364c39521e10a1599c3cffad3f1039999fe727f56bd8545746beb311a060a2`), `build_media.py`, `MEDIA_BUILD.md`, configuration headers and `binaries.json` with SHA-256 values for all seven FFmpeg DLLs and 49 PyAV extensions. The script records exact source and tool URLs and hashes. Run `py -3.12 -X utf8 build_media.py` in the extracted archive on Windows x64.
- `LectureDesk-<version>-windows-x64-audit.json` records the ZIP, source, library versions, license strings, configurations, DLL and notice hashes. Compare against `SHA256SUMS.txt` from the same release. Earlier wheel-based packages are outside this audit and must remain withheld.

You may modify these libraries for your own use and reverse engineer the application to debug such modifications. Close Lecture Desk and replace the ABI-compatible DLLs in `_internal/` together after making a backup. The release audit runs only at build time. No signing key, online approval or application rebuild is required to load compatible replacements.

The `native` directory also includes the CPython 3.12.10 and Tk notices, OpenSSL 3.0.16, libffi 3.4.4, Tcl 8.6.15, zlib 1.3.1, ONNX Runtime 1.28.2 and the MPL 2.0 text for certifi. Microsoft runtime files remain subject to Microsoft's redistribution terms. No separate GCC, x264, x265 or iconv DLL is shipped. The FFmpeg build does not select the version 3 option.
