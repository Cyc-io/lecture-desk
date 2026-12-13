"""Read-only checks for the local Lecture Desk runtime environment."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


PASS = "PASS"
WARNING = "WARNING"
ERROR = "ERROR"


@dataclass(frozen=True)
class ModelFile:
    name: str
    path: Path
    sha256: str | None = None
    expected_size: int | None = None


def dependency_error(module_name: str, display_name: str | None = None) -> str:
    name = display_name or module_name
    return f"缺少关键依赖 {name}。请按项目安装说明重新安装应用依赖后重试。"


def require_dependency(module_name: str, display_name: str | None = None):
    try:
        spec = importlib.util.find_spec(module_name)
    except (ImportError, ValueError):
        spec = None
    if spec is None:
        raise RuntimeError(dependency_error(module_name, display_name))
    try:
        return __import__(module_name)
    except (ImportError, OSError) as exc:
        raise RuntimeError(dependency_error(module_name, display_name)) from exc


def _result(status: str, summary: str, recommendation: str | None = None, **details: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"status": status, "summary": summary, "details": details}
    if recommendation:
        item["recommendation"] = recommendation
    return item


def _version(command: str) -> str | None:
    executable = shutil.which(command)
    if not executable:
        return None
    try:
        result = subprocess.run([executable, "--version"], capture_output=True, text=True,
                                timeout=4, check=False, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    output = (result.stdout or result.stderr).strip().splitlines()
    return output[0][:120] if result.returncode == 0 and output else None


def _file_digest(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class EnvironmentDoctor:
    """Inspect runtime requirements without changing system state.

    ``mode`` accepts ``source`` or ``frozen`` for deterministic application
    integration. When omitted it recognizes PyInstaller's ``sys.frozen`` flag.
    """

    DEPENDENCIES = {
        "httpx": ("httpx", True),
        "numpy": ("numpy", True),
        "cv2": ("opencv-python-headless", True),
        "mss": ("mss", True),
        "av": ("av", True),
        "sherpa_onnx": ("sherpa-onnx", True),
        "websockets": ("websockets", True),
        "docx": ("python-docx", True),
        "PIL": ("Pillow", True),
        "pypdf": ("pypdf", True),
        "pyaudiowpatch": ("PyAudioWPatch", os.name == "nt"),
    }

    def __init__(self, *, project_root: str | os.PathLike[str] | None = None,
                 data_dir: str | os.PathLike[str] | None = None,
                 cache_dir: str | os.PathLike[str] | None = None,
                 model_files: Iterable[ModelFile] = (), app_version: str = "unknown",
                 mode: str | None = None, include_hardware: bool = True) -> None:
        if mode not in (None, "source", "frozen"):
            raise ValueError("mode 必须是 source 或 frozen。")
        self.project_root = Path(project_root or Path.cwd())
        self.data_dir = Path(data_dir) if data_dir else self.project_root / "data"
        self.cache_dir = Path(cache_dir) if cache_dir else self.data_dir / "models"
        self.model_files = tuple(model_files)
        self.app_version = app_version
        self.mode = mode or ("frozen" if getattr(sys, "frozen", False) else "source")
        self.include_hardware = include_hardware

    @staticmethod
    def _writable(path: Path) -> tuple[bool, str | None]:
        try:
            target = path
            while not target.exists() and target != target.parent:
                target = target.parent
            if not target.is_dir():
                return False, "not_a_directory"
            with tempfile.NamedTemporaryFile(prefix=".lecture-doctor-", dir=target, delete=True):
                pass
            return True, None if target == path else "target_missing_parent_writable"
        except OSError as exc:
            return False, type(exc).__name__

    @staticmethod
    def _browsers() -> dict[str, str | None]:
        known: dict[str, list[Path]] = {
            "edge": [Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
                     Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
                     Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Microsoft/Edge/Application/msedge.exe"],
            "chrome": [Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
                       Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
                       Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Google/Chrome/Application/chrome.exe"],
        }
        result: dict[str, str | None] = {}
        for browser, paths in known.items():
            executable = shutil.which("msedge" if browser == "edge" else "chrome")
            found = Path(executable) if executable else next((path for path in paths if path.is_file()), None)
            result[browser] = str(found) if found else None
        return result

    @staticmethod
    def _audio() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if os.name != "nt":
            return ({"status": WARNING, "default_input": None, "default_output": None,
                     "wasapi_loopback": "unsupported_platform"},
                    [{"status": WARNING, "summary": "WASAPI 环回仅适用于 Windows。",
                      "recommendation": "在 Windows 设备上运行应用以检查系统音频环回。", "details": {}}])
        try:
            import pyaudiowpatch as pyaudio
        except (ImportError, OSError):
            return ({"status": WARNING, "default_input": None, "default_output": None,
                     "wasapi_loopback": "dependency_missing"},
                    [{"status": WARNING, "summary": dependency_error("pyaudiowpatch", "PyAudioWPatch"),
                      "recommendation": "安装项目声明的 Windows 音频依赖后重试。", "details": {}}])
        try:
            audio = pyaudio.PyAudio()
        except Exception:
            return ({"status": WARNING, "default_input": None, "default_output": None,
                     "wasapi_loopback": "unavailable"},
                    [_result(WARNING, "无法初始化 Windows 音频设备检查。",
                             "检查音频设备驱动与 PyAudioWPatch 安装后重试。")])
        try:
            defaults: dict[str, Any] = {}
            for kind, method in (("default_input", "get_default_input_device_info"),
                                 ("default_output", "get_default_output_device_info")):
                try:
                    device = getattr(audio, method)()
                    defaults[kind] = {"name": device.get("name"), "host_api": device.get("hostApi")}
                except Exception:
                    defaults[kind] = None
            try:
                api = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
                devices = [audio.get_device_info_by_index(i) for i in range(audio.get_device_count())]
                loopbacks = [device for device in devices if device.get("isLoopbackDevice")]
                supported = bool(api and loopbacks)
                defaults["wasapi_loopback"] = "available" if supported else "not_found"
                defaults["loopback_devices"] = [device.get("name") for device in loopbacks]
                status = PASS if supported else WARNING
            except Exception:
                defaults["wasapi_loopback"] = "unavailable"
                defaults["loopback_devices"] = []
                status = WARNING
            finding = _result(status, "已检查默认音频设备与 WASAPI 环回。",
                               None if status == PASS else "检查 Windows 音频设备、驱动和环回设备设置。",
                               default_input=defaults["default_input"], default_output=defaults["default_output"],
                               wasapi_loopback=defaults["wasapi_loopback"])
            return defaults, [finding]
        finally:
            audio.terminate()

    def run(self) -> dict[str, Any]:
        findings: list[dict[str, Any]] = []
        frozen = self.mode == "frozen"
        os_info = {"name": platform.system(), "release": platform.release(), "version": platform.version(),
                   "architecture": platform.machine(), "bits": struct.calcsize("P") * 8}
        findings.append(_result(PASS if os.name == "nt" else WARNING,
            f"操作系统：{os_info['name']} {os_info['release']} / {os_info['bits']} 位。",
            None if os.name == "nt" else "录音与 WASAPI 功能需要 Windows。", **os_info))

        python = {"version": platform.python_version(), "bits": struct.calcsize("P") * 8,
                  "virtual_environment": sys.prefix != sys.base_prefix,
                  "required": not frozen}
        if frozen:
            findings.append(_result(PASS, "当前为打包运行模式；不要求单独安装 Python。", **python))
        else:
            valid = sys.version_info >= (3, 12) and sys.version_info < (3, 13) and python["bits"] == 64
            findings.append(_result(PASS if valid else ERROR,
                "源码模式 Python 版本符合要求。" if valid else "源码模式需要 64 位 Python 3.12。",
                None if valid else "安装 64 位 Python 3.12 并使用项目虚拟环境。", **python))

        node = _version("node")
        npm = _version("npm")
        node_result = {"node": node, "npm": npm, "required": not frozen}
        findings.append(_result(PASS if frozen or (node and npm) else WARNING,
            "打包模式不需要 Node.js/npm。" if frozen else ("已检测到 Node.js 与 npm。" if node and npm else "未检测到 Node.js 或 npm。"),
            None if frozen or (node and npm) else "仅开发前端资源时需要安装 Node.js/npm；运行源码版不依赖它们。", **node_result))

        if frozen:
            dependencies = {"status": PASS, "required": False, "checked": {},
                            "summary": "依赖随应用打包；不要求用户安装 Python 包。"}
        else:
            checked: dict[str, Any] = {}
            missing = []
            for module, (package, required) in self.DEPENDENCIES.items():
                try:
                    present = importlib.util.find_spec(module) is not None
                except (ImportError, ValueError):
                    present = False
                try:
                    version = importlib.metadata.version(package) if present else None
                except importlib.metadata.PackageNotFoundError:
                    version = "installed; version unavailable" if present else None
                checked[module] = {"installed": present, "version": version, "required": required}
                if not present and required:
                    missing.append(module)
            dependencies = {"status": ERROR if missing else PASS, "required": True, "checked": checked,
                            "missing": missing, "summary": "缺少关键依赖。" if missing else "关键 Python 依赖可用。"}
            findings.append(_result(dependencies["status"], dependencies["summary"],
                "按 requirements.txt 安装缺少的项目依赖。" if missing else None,
                checked=checked, missing=missing))

        browsers = self._browsers()
        browser_status = PASS if any(browsers.values()) else WARNING
        findings.append(_result(browser_status, "浏览器安装情况已检查。" if browser_status == PASS else "未找到 Edge 或 Chrome。",
            None if browser_status == PASS else "安装受支持的 Edge 或 Chrome 浏览器。", **browsers))

        audio, audio_findings = self._audio()
        findings.extend(audio_findings)

        model_checks = []
        for item in self.model_files:
            path = Path(item.path)
            if not path.is_file():
                model_checks.append({"name": item.name, "status": WARNING, "exists": False,
                                     "summary": "模型文件不存在；首次使用时需要下载或离线导入。"})
                continue
            try:
                size = path.stat().st_size
                digest = _file_digest(path) if item.sha256 else None
                valid = (item.expected_size is None or size == item.expected_size) and (item.sha256 is None or digest.lower() == item.sha256.lower())
                model_checks.append({"name": item.name, "status": PASS if valid else ERROR,
                                     "exists": True, "size": size, "sha256": digest,
                                     "summary": "模型文件完整。" if valid else "模型文件完整性校验失败。"})
            except OSError:
                model_checks.append({"name": item.name, "status": ERROR, "exists": True,
                                     "summary": "模型文件无法读取。"})
        if model_checks:
            statuses = {item["status"] for item in model_checks}
            model_status = ERROR if ERROR in statuses else WARNING if WARNING in statuses else PASS
            findings.append(_result(model_status, "模型缓存完整性已检查。",
                "重新下载或通过可信离线来源导入对应模型。" if model_status != PASS else None,
                files=model_checks, cache_directory=str(self.cache_dir)))
        else:
            findings.append(_result(WARNING, "未配置待校验的模型清单。",
                                    "集成时传入明确的模型文件名、大小和 SHA-256。"))

        data_ok, data_error = self._writable(self.data_dir)
        cache_ok, cache_error = self._writable(self.cache_dir)
        findings.append(_result(PASS if data_ok else ERROR,
            "数据目录可写。" if data_ok else "数据目录不可写。",
            None if data_ok else "检查目录权限或在应用设置中选择可写的数据目录。",
            directory=str(self.data_dir), error=data_error))
        findings.append(_result(PASS if cache_ok else ERROR,
            "模型缓存目录可写。" if cache_ok else "模型缓存目录不可写。",
            None if cache_ok else "检查模型缓存目录权限或可用磁盘空间。",
            directory=str(self.cache_dir), error=cache_error))
        try:
            disk_target = self.data_dir
            while not disk_target.exists() and disk_target != disk_target.parent:
                disk_target = disk_target.parent
            if not disk_target.exists():
                disk_target = self.project_root
            usage = shutil.disk_usage(disk_target)
            disk = {"free_bytes": usage.free, "total_bytes": usage.total}
            findings.append(_result(PASS if usage.free >= 512 * 1024 * 1024 else WARNING,
                "剩余磁盘空间充足。" if usage.free >= 512 * 1024 * 1024 else "剩余磁盘空间低于 512 MiB。",
                None if usage.free >= 512 * 1024 * 1024 else "清理磁盘空间后再下载或录制。", **disk))
        except OSError:
            disk = {"free_bytes": None, "total_bytes": None}
            findings.append(_result(WARNING, "无法读取剩余磁盘空间。"))

        try:
            katex_js = self.project_root / "node_modules/katex/dist/katex.min.js"
            md_js = self.project_root / "node_modules/markdown-it/dist/browser/markdown-it.umd.min.js"
            assets_ok = katex_js.is_file() and md_js.is_file()
            findings.append(_result(
                PASS if assets_ok else WARNING,
                "前端离线渲染资源（KaTeX / markdown-it）已就绪。" if assets_ok else "缺少前端离线渲染资源（node_modules）。",
                None if assets_ok else ("请重新解压完整客户端程序包。" if frozen else "运行 start.bat 或 npm ci 安装 KaTeX 与 markdown-it 离线包。"),
                katex=katex_js.is_file(), markdown_it=md_js.is_file(),
            ))
        except OSError:
            pass

        hardware = {"processor": platform.processor() or None, "logical_cpu_count": os.cpu_count()} if self.include_hardware else None
        overall = ERROR if any(item["status"] == ERROR for item in findings) else WARNING if any(item["status"] == WARNING for item in findings) else PASS
        return {"schema_version": 1, "app_version": self.app_version, "mode": self.mode,
                "overall": overall, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "os": os_info, "python": python, "node_npm": node_result,
                "dependencies": dependencies, "browsers": browsers, "audio": audio,
                "disk": disk, "hardware": hardware, "findings": findings}
