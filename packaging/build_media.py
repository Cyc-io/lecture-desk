"""Build the Windows decoder runtime from verified, unmodified release tarballs."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
FFMPEG = "ffmpeg-8.1.3"
PYAV = "av-18.1.1"
LLVM = "llvm-mingw-20261202-ucrt-x86_64"
MAKE = "make-4.4.1-3-x86_64.pkg.tar.zst"
SIGNER = "FCF986EA15E6E293A5644F10B4322F04D67658D8"
SOURCES = {
    f"{FFMPEG}.tar.xz": (
        f"https://ffmpeg.org/releases/{FFMPEG}.tar.xz",
        "7138d28c96d9d3e3af4ee3d8cad72741f8ffb40da90c1112235dea3ecd3178a3"),
    f"{FFMPEG}.tar.xz.asc": (
        f"https://ffmpeg.org/releases/{FFMPEG}.tar.xz.asc",
        "5f2880c7fea01f8694d30cb9d06362f77241ee67ce5926b157a226b18f08a538"),
    "ffmpeg-devel.asc": ("https://ffmpeg.org/ffmpeg-devel.asc",
                         "397b3becedcd5a98769967ff1ff8501ddc89f8368b8f766e4701377d7dbaabe5"),
    f"{PYAV}.tar.gz": (
        "https://files.pythonhosted.org/packages/d8/d0/879cbd987c085e3c0d45e1bb2e30445f8f5d9265603e3580c71c28687002/av-18.1.1.tar.gz",
        "2e364c39521e10a1599c3cffad3f1039999fe727f56bd8545746beb311a060a2"),
}
TOOLS = {
    f"{LLVM}.zip": ("https://api.github.com/repos/mstorsjo/llvm-mingw/releases/assets/823083224",
                    "89853ceeae5863c9e69b13576d0da910b586aff5b250a3a4c2951cd71b497158"),
    MAKE: (f"https://repo.msys2.org/msys/x86_64/{MAKE}",
           "af0bdba17f06fe037f0194069adaa31a8fe45f1a11381501896aea1fae37bd5d"),
}
LIBRARIES = {"avutil": "60.26.103", "avcodec": "62.28.103", "avformat": "62.12.103",
             "avdevice": "62.3.103", "avfilter": "11.14.103", "swscale": "9.5.103", "swresample": "6.3.103"}
DLLS = {f"{name}-{version.split('.')[0]}.dll": name for name, version in LIBRARIES.items()}
CONFIGURE = (
    "--prefix=../prefix --target-os=mingw32 --arch=x86_64 --cc=clang --cxx=clang++ --ar=llvm-ar "
    "--ranlib=llvm-ranlib --nm=llvm-nm --strip=llvm-strip --enable-shared --disable-static "
    "--disable-autodetect --disable-programs --disable-doc --disable-debug --disable-x86asm "
    "--disable-network --disable-everything --enable-protocol=file "
    "--enable-demuxer=mov,matroska,mp3,wav,aac,flac,ogg "
    "--enable-parser=aac,aac_latm,ac3,flac,h264,hevc,mpegaudio,mpeg4video,mpegvideo,opus,vorbis,vp8,vp9,av1 "
    "--enable-decoder=h264,hevc,mpeg4,mpeg2video,mjpeg,vp8,vp9,aac,aac_latm,ac3,eac3,alac,flac,mp3,mp3float,"
    "mp2,opus,vorbis,pcm_s16le,pcm_s24le,pcm_s32le,pcm_u8,pcm_f32le,pcm_f64le,pcm_alaw,pcm_mulaw "
    "--enable-filter=aresample,aformat,scale,format,buffer,buffersink,abuffer,abuffersink "
    "--extra-ldflags=-Wl,--no-insert-timestamp"
).split()


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(cache: Path, name: str, url: str, digest: str) -> Path:
    path = cache / name
    if not path.exists():
        partial = path.with_suffix(path.suffix + ".part")
        subprocess.run(["curl.exe", "-fsSL", "--proto", "=https", "--retry", "3", "--retry-all-errors",
                        "-H", "Accept: application/octet-stream", "-o", partial, url], check=True)
        if sha256(partial) != digest:
            raise ValueError(f"Download SHA-256 mismatch: {name}")
        partial.replace(path)
    if sha256(path) != digest:
        raise ValueError(f"Cached SHA-256 mismatch: {name}")
    return path


def build_ffmpeg(work: Path, cache: Path, jobs: int) -> None:
    git = Path(shutil.which("git.exe")).resolve().parent.parent
    bash = git / "bin/bash.exe"
    for name, (url, digest) in (SOURCES | TOOLS).items():
        path = fetch(cache, name, url, digest)
        if name.endswith(".asc"):
            shutil.copyfile(path, work / name)
    script = f"""set -eu
export PATH=/usr/bin LC_ALL=C
mkdir gpg
gpg --batch --homedir ./gpg --dearmor -o ./gpg/release.gpg ffmpeg-devel.asc
gpgv --homedir ./gpg --keyring ./gpg/release.gpg --status-fd 1 {FFMPEG}.tar.xz.asc ../{FFMPEG}.tar.xz > signature.log
grep -F '[GNUPG:] VALIDSIG {SIGNER} ' signature.log
"""
    subprocess.run([bash, "--noprofile", "--norc", "-c", script], cwd=work, check=True)
    for name in (f"{LLVM}.zip", MAKE, f"{FFMPEG}.tar.xz", f"{PYAV}.tar.gz"):
        extra = ["usr/bin/make.exe"] if name == MAKE else []
        subprocess.run(["tar.exe", "-xf", cache / name, *extra], cwd=work, check=True)
    commands = f"""set -eu
export PATH="$PWD/{LLVM}/bin:$PWD/usr/bin:/usr/bin" LC_ALL=C
unset CFLAGS CPPFLAGS CXXFLAGS LDFLAGS LIBRARY_PATH CPATH MAKEFLAGS PKG_CONFIG_PATH
cd {FFMPEG}
./configure "$@"
make -j{jobs}
make install
"""
    with (cache / "compile.log").open("wb") as log:
        subprocess.run([bash, "--noprofile", "--norc", "-c", commands, "build", *CONFIGURE],
                       cwd=work, check=True, stdout=log, stderr=subprocess.STDOUT)


def build_pyav(work: Path, runtime: Path, jobs: int) -> None:
    base = Path(sys.base_prefix)
    source = work / PYAV
    for path in (source / "av").rglob("*.py"):
        if path.name in {"__init__.py", "about.py", "datasets.py", "__main__.py"}:
            dest = runtime / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
    for name in DLLS:
        shutil.copyfile(work / "prefix/bin" / name, runtime / name)

    def compile_module(module: Path) -> None:
        relative = module.relative_to(source / "src")
        inputs = [relative]
        if module.name == "loudnorm.c":
            inputs.append(relative.with_name("loudnorm_impl.c"))
        subprocess.run([work / LLVM / "bin/clang.exe", "-shared", "-O2", "-DPy_LIMITED_API=0x030B0000",
                        "-I", base / "include", "-I", work / "prefix/include", *inputs, base / "libs/python3.lib",
                        "-L", work / "prefix/lib", *(f"-l{name}" for name in LIBRARIES),
                        "-Wl,--no-insert-timestamp", "-o", runtime / relative.with_suffix(".pyd")],
                       cwd=source / "src", check=True)

    modules = [path for path in (source / "src/av").rglob("*.c") if path.name != "loudnorm_impl.c"]
    if len(modules) != 49:
        raise ValueError("Unexpected PyAV sdist layout")
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        list(pool.map(compile_module, modules))
    subprocess.run([sys.executable, "-ISB", "-c",
                    "import os,sys; sys.path.insert(0,os.getcwd()); dlls=os.add_dll_directory(os.getcwd()); "
                    "import av; print(av.__version__, av.ffmpeg_version_info, av.library_versions)"],
                   cwd=runtime, check=True)


def build(cache: Path, runtime: Path, archive: Path) -> None:
    if sys.platform != "win32" or sys.version_info[:3] != (3, 12, 10) or sys.maxsize <= 2**32:
        raise RuntimeError("Use Windows x64 CPython 3.12.10 with headers and python3.lib")
    jobs = min(10, os.cpu_count() or 2)
    cache.mkdir(exist_ok=True, parents=True)
    runtime.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        work = Path(temp)
        print(f"Verifying inputs and compiling FFmpeg (log: {cache / 'compile.log'})", flush=True)
        build_ffmpeg(work, cache, jobs)
        print("Compiling PyAV from sdist C sources", flush=True)
        build_pyav(work, runtime, jobs)
        binaries = {path.relative_to(runtime).as_posix(): sha256(path) for path in sorted(runtime.rglob("*"))
                    if path.suffix in {".dll", ".pyd"}}
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
            for name in SOURCES:
                output.write(cache / name, f"inputs/{name}")
            for name in ("build_media.py", "MEDIA_BUILD.md"):
                output.write(HERE / name, name)
            for name in ("config.h", "config_components.h"):
                output.write(work / FFMPEG / name, name)
            output.writestr("binaries.json", json.dumps(binaries, indent=2, sort_keys=True))


if __name__ == "__main__":
    build(HERE / "inputs", HERE / "runtime", HERE / "rebuilt.zip")
