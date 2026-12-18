"""Verify Windows release assets against the reviewed source and binary inventories."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import zipfile

from build_media import CONFIGURE, DLLS, HERE, LIBRARIES, SOURCES, sha256

ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from replay_companion.version import APP_VERSION

INVENTORY = json.loads((HERE / "windows-inventory.json").read_text(encoding="utf-8"))
LAYOUT_SHA256 = "7c1329d2c826d41e31f683d584177e7abd829c9942a85ebe22de65dd4d462b30"
CONFIG_HASHES = {
    "binaries.json": "bbe13f48f19a2e5fc8adc87fad3ae547a8d08a22fc8302bbe38fda8b40f9a406",
    "config.h": "96660353dfbd673b074178992320a46e3f7be5b22ae0f14bc41a9629b5e1b14c",
    "config_components.h": "fb78fc87ce86d584e0a4302df238a7d052e9442c9bd7b7c20472b2a1174a2c2b",
}


def artifact_paths(dist: Path) -> tuple[Path, Path, Path]:
    stem = f"LectureDesk-{APP_VERSION}"
    return (dist / f"{stem}-windows-x64-portable.zip", dist / f"{stem}-third-party-corresponding-source.zip",
            dist / f"{stem}-windows-x64-audit.json")


def check_member(name: str) -> str:
    if not name.startswith("LectureDesk/") or "\\" in name or ":" in name:
        raise ValueError(f"Unexpected ZIP path: {name}")
    parts = name.split("/")[1:]
    if any(not part or part.endswith((" ", ".")) for part in parts):
        raise ValueError(f"Ambiguous ZIP path: {name}")
    relative = "/".join(parts)
    lower = relative.casefold()
    if relative in INVENTORY:
        return relative
    forbidden = {"data", "browser_profile", "logs", "cache", "captures", "models", "notes", "exports",
                 "credentials", "courses", "sessions", "secrets", "__pycache__", "user data"}
    if (any(part in forbidden or part.startswith(".") for part in lower.split("/"))
            or re.search(r"(^|/)(config\.|session\.|tokens?\.|cookies?|credentials?|secret|api[_-]?key|board-|note\.)", lower)
            or lower.endswith(".dll")
            or PurePosixPath(lower).suffix in {
                ".json", ".jsonl", ".db", ".sqlite", ".sqlite3", ".ini", ".env", ".log", ".key", ".pem", ".pfx",
                ".onnx", ".pt", ".pth", ".bin", ".safetensors", ".gguf", ".wav", ".mp4", ".webm", ".mov", ".mkv",
                ".ogg", ".m4a", ".mp3", ".flac", ".aac", ".jpeg", ".jpg", ".png", ".docx", ".pptx", ".pdf", ".srt"}
            or "opencv_videoio_ffmpeg" in lower or "libx264" in lower or "libx265" in lower):
        raise ValueError(f"Forbidden runtime, private or codec file: {relative}")
    return relative


def verify_source(source: Path) -> dict[str, str]:
    expected = {f"inputs/{name}": digest for name, (_, digest) in SOURCES.items()}
    expected.update(CONFIG_HASHES)
    expected.update({name: sha256(HERE / name) for name in ("build_media.py", "MEDIA_BUILD.md")})
    with zipfile.ZipFile(source) as archive:
        if sorted(archive.namelist()) != sorted(expected):
            raise ValueError("Unexpected or missing corresponding-source members")
        for name, digest in expected.items():
            if hashlib.sha256(archive.read(name)).hexdigest() != digest:
                raise ValueError(f"Corresponding source mismatch: {name}")
        return json.loads(archive.read("binaries.json"))


def check_probe(name: str, version: str, license_text: str, configuration: str) -> None:
    if version != LIBRARIES[name] or license_text != "LGPL version 2.1 or later":
        raise ValueError(f"Unexpected {name} version/license: {version}, {license_text}")
    if shlex.split(configuration) != CONFIGURE:
        raise ValueError(f"Unexpected {name} configuration: {configuration}")


def probe(directory: Path) -> dict:
    result = {}
    with os.add_dll_directory(str(directory)):
        for filename, name in DLLS.items():
            library = ctypes.CDLL(str(directory / filename), winmode=0x900)
            actual = ctypes.create_unicode_buffer(32768)
            ctypes.windll.kernel32.GetModuleFileNameW(ctypes.c_void_p(library._handle), actual, len(actual))
            if Path(actual.value) != directory / filename:
                raise ValueError(f"Unexpected DLL loaded for {filename}")
            version_func = getattr(library, f"{name}_version")
            version_func.restype = ctypes.c_uint
            packed = version_func()
            fields = {"version": ".".join(str((packed >> shift) & 255) for shift in (16, 8, 0))}
            for key in ("license", "configuration"):
                function = getattr(library, f"{name}_{key}")
                function.restype = ctypes.c_char_p
                fields[key] = function().decode("utf-8")
            check_probe(name, fields["version"], fields["license"], fields["configuration"])
            if name == "avcodec":
                library.av_codec_iterate.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
                library.av_codec_iterate.restype = ctypes.c_void_p
                library.av_codec_is_encoder.argtypes = [ctypes.c_void_p]
                iterator = ctypes.c_void_p()
                while codec := library.av_codec_iterate(ctypes.byref(iterator)):
                    if library.av_codec_is_encoder(codec):
                        raise ValueError("Encoder in decode-only distribution")
            result[name] = fields
    return result


def audit(portable: Path, source: Path, report: Path, bundle: Path | None = None) -> None:
    built = verify_source(source)
    hashes = {}
    seen = set()
    with zipfile.ZipFile(portable) as archive, tempfile.TemporaryDirectory() as tmp:
        for entry in archive.infolist():
            relative = check_member(entry.filename)
            if relative.casefold() in seen or stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError(f"Duplicate or symlink in ZIP: {relative}")
            seen.add(relative.casefold())
            with archive.open(entry) as stream:
                hashes[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
        for name, digest in INVENTORY.items():
            if hashes.get(name) != digest:
                raise ValueError(f"Missing or changed DLL, license or resource: {name}")
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            if hashes.get(name) != sha256(ROOT / name):
                raise ValueError(f"Missing or changed notice: {name}")
        layout = hashlib.sha256("\n".join(sorted(hashes)).encode()).hexdigest()
        if layout != LAYOUT_SHA256:
            raise ValueError(f"Unreviewed package file layout: {layout}")
        media = {name.removeprefix("_internal/"): digest for name, digest in hashes.items()
                 if name.startswith("_internal/av/") or name.removeprefix("_internal/") in DLLS}
        if len(media) != len(DLLS) + 49 or media != built:
            raise ValueError("FFmpeg/PyAV binaries differ from corresponding-source manifest")
        if bundle is not None:
            local = {path.relative_to(bundle).as_posix(): sha256(path) for path in bundle.rglob("*") if path.is_file()}
            if local != hashes:
                raise ValueError("Inno input directory differs from audited ZIP")
        for name in DLLS:
            (Path(tmp) / name).write_bytes(archive.read(f"LectureDesk/_internal/{name}"))
        child = subprocess.run([sys.executable, "-E", "-s", __file__, "--probe", tmp],
                               capture_output=True, text=True)
        if child.returncode:
            raise ValueError(f"DLL runtime check failed: {child.stderr}")
        libraries = json.loads(child.stdout)
    evidence = {"portable": portable.name, "sha256": sha256(portable), "bytes": portable.stat().st_size,
                "source": source.name, "source_sha256": sha256(source), "source_bytes": source.stat().st_size,
                "layout_sha256": layout, "files": len(hashes), "libraries": libraries,
                "dlls": {key: value for key, value in hashes.items() if key.lower().endswith(".dll")},
                "licenses": {key: value for key, value in hashes.items() if key.startswith("THIRD_PARTY_LICENSES/")}}
    report.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Verified {len(evidence['dlls'])} DLLs, {len(evidence['licenses'])} licenses and {source.name}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        print(json.dumps(probe(Path(sys.argv[2]))))
    elif len(sys.argv) == 1:
        audit(*artifact_paths(ROOT / "dist"), ROOT / "dist/LectureDesk")
    else:
        raise SystemExit("Usage: python packaging/audit_windows.py")
