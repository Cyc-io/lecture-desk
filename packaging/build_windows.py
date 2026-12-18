"""Reproducible Windows x64 standalone client builder for Lecture Desk.

Builds:
  1. dist/LectureDesk/LectureDesk.exe (PyInstaller onedir portable bundle)
  2. dist/LectureDesk-<version>-windows-x64-portable.zip
  3. dist/LectureDesk-<version>-windows-x64-setup.exe (when Inno Setup 6 ISCC.exe is installed)
  4. Matching third-party corresponding source, audit report and SHA256SUMS.txt

Security invariants:
  - Never bundles user data/, models/, .env, browser_profile/, logs/, or .git/.
  - Writes portable.marker for portable ZIP and uses installed.marker in Inno Setup so
    upgrades never overwrite %LOCALAPPDATA%\\LectureDesk\\data or portable data/.
  - Unsigned binary is explicitly documented (never fakes signatures).
"""
from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from generate_icon import generate_assets  # noqa: E402
from build_media import DLLS, build, sha256  # noqa: E402
from audit_windows import audit, artifact_paths  # noqa: E402
from replay_companion.version import APP_NAME, APP_VERSION, APP_VERSION_TUPLE  # noqa: E402


def _write_version_file(target: Path) -> Path:
    v = APP_VERSION_TUPLE
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={v},
    prodvers={v},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
      StringTable(
        '080404B0',
        [StringStruct('CompanyName', 'Lecture Desk Contributors'),
        StringStruct('FileDescription', 'Lecture Desk - Local-First Classroom Note Workbench'),
        StringStruct('FileVersion', '{APP_VERSION}'),
        StringStruct('InternalName', 'LectureDesk'),
        StringStruct('LegalCopyright', 'AGPL-3.0-or-later'),
        StringStruct('OriginalFilename', 'LectureDesk.exe'),
        StringStruct('ProductName', '{APP_NAME}'),
        StringStruct('ProductVersion', '{APP_VERSION}')])
      ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _find_iscc() -> Path | None:
    found = shutil.which("iscc")
    if found:
        return Path(found)
    for cand in (
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ):
        if cand.is_file():
            return cand
    return None


def _collect_third_party_licenses(bundle_dir: Path) -> int:
    """Copy license texts of bundled Python & frontend packages into THIRD_PARTY_LICENSES/."""
    target_root = bundle_dir / "THIRD_PARTY_LICENSES"
    target_root.mkdir(parents=True, exist_ok=True)
    runtime_pkgs = {
        "anyio",
        "bottle",
        "certifi",
        "cffi",
        "clr-loader",
        "h11",
        "httpcore",
        "httpx",
        "idna",
        "lxml",
        "mss",
        "numpy",
        "opencv-python-headless",
        "pillow",
        "proxy-tools",
        "pyaudiowpatch",
        "pycparser",
        "pyinstaller",
        "pypdf",
        "python-docx",
        "python-pptx",
        "xlsxwriter",
        "pythonnet",
        "pywebview",
        "sherpa-onnx",
        "sherpa_onnx",
        "typing-extensions",
        "typing_extensions",
        "websockets",
    }
    native = target_root / "native"
    shutil.copytree(ROOT / "packaging/licenses", native)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", native / "Python.txt")
    shutil.copyfile(Path(sys.base_prefix) / "tcl/tk8.6/license.terms", native / "Tk.txt")
    copied = len(list(native.iterdir()))
    for dist in importlib.metadata.distributions():
        raw_name = (dist.metadata.get("Name") or "").strip()
        norm = raw_name.lower().replace("_", "-")
        if norm not in {p.replace("_", "-") for p in runtime_pkgs}:
            continue
        dist_dir = Path(dist._path)
        pkg_out = target_root / f"{norm}-{dist.version}"
        for lic_file in sorted(dist_dir.rglob("*")):
            if not lic_file.is_file():
                continue
            lname = lic_file.name.lower()
            if not any(k in lname for k in ("licen", "copying", "notice")):
                continue
            rel = lic_file.relative_to(dist_dir)
            dest = pkg_out / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(lic_file, dest)
            copied += 1

    for nm_pkg in ("katex", "markdown-it"):
        lic_src = ROOT / "node_modules" / nm_pkg / "LICENSE"
        if lic_src.is_file():
            dest = target_root / f"npm-{nm_pkg}" / "LICENSE"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(lic_src, dest)
            copied += 1
    return copied


def _build_portable_zip(bundle_dir: Path, zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(bundle_dir.rglob("*")):
            if file_path.is_symlink() or file_path.is_junction():
                raise ValueError(f"Link in bundle: {file_path}")
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(bundle_dir)
            zf.write(file_path, Path("LectureDesk") / rel)
    return zip_path


def main() -> int:
    if importlib.util.find_spec("av") is not None:
        raise SystemExit("Use a clean build venv without av: pip install -r packaging/windows-requirements.txt")
    for line in (ROOT / "packaging/windows-requirements.txt").read_text().splitlines():
        name, version = line.split("==")
        if importlib.metadata.version(name) != version:
            raise SystemExit(f"Expected {line}")
    katex_dir = ROOT / "node_modules" / "katex" / "dist"
    md_dir = ROOT / "node_modules" / "markdown-it" / "dist" / "browser"
    if not (katex_dir / "katex.min.js").is_file() or not (md_dir / "markdown-it.umd.min.js").is_file():
        raise SystemExit("Missing node_modules KaTeX/markdown-it assets. Run `npm ci` first.")

    ico_path, _ = generate_assets(ROOT)
    build_dir = ROOT / "build" / "pyinstaller"
    dist_dir = ROOT / "dist"
    version_file = _write_version_file(build_dir / "file_version_info.txt")
    dist_dir.mkdir(exist_ok=True)
    zip_path, source_path, report_path = artifact_paths(dist_dir)
    setup_exe = dist_dir / f"LectureDesk-{APP_VERSION}-windows-x64-setup.exe"
    with tempfile.TemporaryDirectory(dir=build_dir) as temp:
        runtime = Path(temp) / "runtime"
        candidate = Path(temp) / source_path.name
        build(ROOT / "build/media", runtime, candidate)
        freeze(ico_path, build_dir, dist_dir, version_file, runtime, katex_dir, md_dir)
        bundle_dir = dist_dir / "LectureDesk"
        portable = _build_portable_zip(bundle_dir, Path(temp) / zip_path.name)
        audit(portable, candidate, Path(temp) / report_path.name, bundle_dir)
        for path in (zip_path, source_path, report_path):
            (Path(temp) / path.name).replace(path)

    artifacts = [zip_path, source_path, report_path]
    iscc = _find_iscc()
    setup_exe.unlink(missing_ok=True)
    if iscc is not None:
        subprocess.run([iscc, "/Qp", f"/DAppVersion={APP_VERSION}", ROOT / "packaging/LectureDesk.iss"],
                       cwd=ROOT, check=True)
        artifacts.append(setup_exe)
    else:
        print("Inno Setup not found, skipping setup.exe", flush=True)
    sums = "".join(f"{sha256(path)}  {path.name}\n" for path in artifacts)
    (dist_dir / "SHA256SUMS.txt").write_text(sums, encoding="utf-8")
    print(sums, flush=True)
    return 0


def freeze(ico_path: Path, build_dir: Path, dist_dir: Path, version_file: Path,
           runtime: Path, katex_dir: Path, md_dir: Path) -> None:

    # Clean old LectureDesk bundle dir to prevent stale binaries
    bundle_dir = dist_dir / "LectureDesk"
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)

    sep = ";" if os.name == "nt" else ":"
    add_data = [
        f"{ROOT / 'web'}{sep}web",
        f"{katex_dir}{sep}node_modules/katex/dist",
        f"{md_dir}{sep}node_modules/markdown-it/dist/browser",
        f"{ROOT / 'replay_companion' / 'player_audio.js'}{sep}replay_companion",
        f"{ico_path}{sep}packaging/assets",
        f"{ROOT / 'LICENSE'}{sep}.",
    ]
    notices = ROOT / "THIRD_PARTY_NOTICES.md"
    if notices.is_file():
        add_data.append(f"{notices}{sep}.")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name", "LectureDesk",
        "--icon", str(ico_path),
        "--version-file", str(version_file),
        "--distpath", str(dist_dir),
        "--workpath", str(build_dir / "work"),
        "--specpath", str(build_dir),
        "--collect-all", "sherpa_onnx",
        "--collect-all", "webview",
        "--collect-all", "pythonnet",
        "--collect-all", "clr_loader",
        "--collect-binaries", "cffi",
        "--paths", str(runtime),
        "--additional-hooks-dir", str(ROOT / "packaging/hooks"),
        "--collect-binaries", "cv2",
        "--collect-data", "docx",
        "--collect-data", "pptx",
        "--collect-submodules", "pypdf",
        "--hidden-import", "pyaudiowpatch",
        "--hidden-import", "mss",
        "--hidden-import", "tkinter",
        "--hidden-import", "bottle",
        "--hidden-import", "proxy_tools",
        "--hidden-import", "cffi",
        "--hidden-import", "webview",
        "--hidden-import", "replay_companion.region",
        "--hidden-import", "replay_companion.desktop",
        "--exclude-module", "pytest",
        "--exclude-module", "matplotlib",
        "--exclude-module", "scipy",
        "--exclude-module", "pandas",
    ]
    for item in add_data:
        cmd.extend(["--add-data", item])
    for name in DLLS:
        cmd.extend(["--add-binary", f"{runtime / name}{sep}."])
    for path in sorted((runtime / "av").rglob("*.pyd")):
        cmd.extend(["--hidden-import", ".".join(path.relative_to(runtime).with_suffix("").parts)])
    cmd.append(str(ROOT / "launcher.py"))

    print("Running PyInstaller:", " ".join(cmd), flush=True)
    env = {**os.environ, "PATH": str(runtime) + os.pathsep + os.environ["PATH"], "PYTHONPATH": str(runtime)}
    subprocess.run(cmd, cwd=str(ROOT), env=env, check=True)

    exe_path = bundle_dir / "LectureDesk.exe"
    if not exe_path.is_file():
        raise SystemExit("Build failed: LectureDesk.exe not found")

    # Mark portable distribution and include quick-start text
    (bundle_dir / "portable.marker").write_text("portable\n", encoding="utf-8")
    (bundle_dir / "README-便携版说明.txt").write_text(
        f"拾课（Lecture Desk） v{APP_VERSION} Windows x64 便携版（未代码签名）\n\n"
        "1. 直接双击 LectureDesk.exe 即可运行，无需安装 Python 或 Node.js。\n"
        "2. 便携版默认将笔记、配置与模型保存在本目录下的 data\\ 文件夹中。\n"
        "3. 升级新版本时，请勿删除或覆盖已有 data\\ 文件夹。\n"
        "4. 如 Windows SmartScreen 弹出未签名提示，请确认文件来源为官方 GitHub Releases 并核对 SHA-256。\n"
        "5. 首次使用离线语音转写时，请在「设置与诊断 → 本地语音模型」下载或离线导入 SenseVoice 模型。\n"
        "6. 本程序动态使用 FFmpeg 8.1.3（LGPL 2.1 或更高版本），许可与替换方法见 THIRD_PARTY_NOTICES.md。\n"
        f"   同版下载页提供 LectureDesk-{APP_VERSION}-third-party-corresponding-source.zip。\n",
        encoding="utf-8",
    )

    # Strip unused OpenCV bundled FFmpeg DLL (Lecture Desk uses PyAV, never cv2.VideoCapture)
    unused_cv2_ffmpeg = list((bundle_dir / "_internal" / "cv2").glob("opencv_videoio_ffmpeg*.dll"))
    for dll in unused_cv2_ffmpeg:
        dll.unlink(missing_ok=True)
        print(f"Stripped unused OpenCV FFmpeg DLL: {dll.name}", flush=True)

    # Strip non-x64 native DLLs from pywebview / clr_loader in x64-only bundles
    for non_x64 in (
        bundle_dir / "_internal" / "webview" / "lib" / "WebBrowserInterop.x86.dll",
        bundle_dir / "_internal" / "webview" / "lib" / "runtimes" / "win-x86",
        bundle_dir / "_internal" / "webview" / "lib" / "runtimes" / "win-arm64",
        bundle_dir / "_internal" / "clr_loader" / "ffi" / "dlls" / "x86",
    ):
        if non_x64.is_dir():
            shutil.rmtree(non_x64, ignore_errors=True)
        elif non_x64.is_file():
            non_x64.unlink(missing_ok=True)

    # pywebview probes all three architecture directories at import. Keep the
    # empty search paths in ZIP/installer builds without bundling foreign DLLs.
    for arch in ("win-x86", "win-arm64"):
        native = bundle_dir / "_internal/webview/lib/runtimes" / arch / "native"
        native.mkdir(parents=True, exist_ok=True)
        (native / "placeholder.txt").touch()

    # Strip Windows SDK UCRT API-set forwarders/ucrtbase if picked up from build hosts
    # (Windows 10/11 ships UCRT as an OS component in System32; keep reviewed inventory exact)
    for pattern in ("api-ms-win-*.dll", "ucrtbase.dll"):
        for dll in sorted((bundle_dir / "_internal").glob(pattern)):
            dll.unlink(missing_ok=True)
            print(f"Stripped host OS UCRT DLL: {dll.name}", flush=True)

    # Copy LICENSE, THIRD_PARTY_NOTICES, and bundled package license texts for top-level visibility
    shutil.copy2(ROOT / "LICENSE", bundle_dir / "LICENSE")
    if notices.is_file():
        shutil.copy2(notices, bundle_dir / "THIRD_PARTY_NOTICES.md")
    lic_count = _collect_third_party_licenses(bundle_dir)
    print(f"Collected {lic_count} third-party license files into THIRD_PARTY_LICENSES/", flush=True)



if __name__ == "__main__":
    raise SystemExit(main())
