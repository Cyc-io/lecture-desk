"""Safe GitHub Releases update checker and SHA-256 verified Windows self-updater.

Design guarantees:
  - Read-only check never downloads or executes anything unless the user explicitly confirms.
  - Official-host allowlist on both API metadata and every redirect hop during binary download.
  - Mandatory SHA-256 verification against the matching release's SHA256SUMS.txt (and asset digest).
  - Portable ZIP entries are validated against traversal/symlinks before extraction.
  - Preserves user data (%LOCALAPPDATA%\\LectureDesk\\data or portable data\\) across upgrades.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlsplit
import zipfile

import httpx

from .provider import Problem
from .runtime import app_dir, runtime_mode
from .version import (
    APP_VERSION,
    GITHUB_OWNER,
    GITHUB_RELEASES_API,
    GITHUB_RELEASES_URL,
    GITHUB_REPO,
    is_newer_version,
    is_prerelease_version,
)

MAX_UPDATE_BYTES = 512 * 1024 * 1024
MAX_CHECKSUM_BYTES = 1024 * 1024
_OFFICIAL_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
_SHA_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")

_APPLY_PS1 = r"""param(
  [int]$TargetPid,
  [string]$Mode,
  [string]$SourcePath,
  [string]$AppDir,
  [string]$ExePath,
  [string]$CleanupDir
)
$ErrorActionPreference = 'Stop'
if ($TargetPid -gt 0) {
  try { Wait-Process -Id $TargetPid -Timeout 25 -ErrorAction SilentlyContinue } catch {}
  Start-Sleep -Milliseconds 700
}
if ($Mode -eq 'installed') {
  $proc = Start-Process -FilePath $SourcePath -ArgumentList @('/SILENT', '/NORESTART', '/CLOSEAPPLICATIONS') -Wait -PassThru
  if ($proc.ExitCode -ne 0) { exit $proc.ExitCode }
} elseif ($Mode -eq 'portable') {
  for ($attempt = 0; $attempt -lt 5; $attempt++) {
    try {
      Get-ChildItem -LiteralPath $SourcePath -Force | ForEach-Object {
        if ($_.Name -ieq 'data' -or $_.Name -ieq 'portable.marker') { return }
        $dest = Join-Path $AppDir $_.Name
        if ($_.PSIsContainer) {
          Copy-Item -LiteralPath $_.FullName -Destination $AppDir -Recurse -Force
        } else {
          Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
        }
      }
      break
    } catch {
      if ($attempt -ge 4) { throw }
      Start-Sleep -Milliseconds 500
    }
  }
} else {
  exit 2
}
if ($ExePath -and (Test-Path -LiteralPath $ExePath)) {
  Start-Process -FilePath $ExePath -WorkingDirectory $AppDir
}
if ($CleanupDir -and (Test-Path -LiteralPath $CleanupDir)) {
  try { Remove-Item -LiteralPath $CleanupDir -Recurse -Force -ErrorAction SilentlyContinue } catch {}
}
"""


def _is_official_release_url(url: str) -> bool:
    try:
        parsed = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    prefix = f"/{GITHUB_OWNER.lower()}/{GITHUB_REPO.lower()}/releases"
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "github.com"
        and parsed.path.lower().startswith(prefix)
    )


def _is_official_asset_url(url: str) -> bool:
    try:
        parsed = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _OFFICIAL_DOWNLOAD_HOSTS:
        return False
    if host == "github.com":
        prefix = f"/{GITHUB_OWNER.lower()}/{GITHUB_REPO.lower()}/releases/download/"
        return parsed.path.lower().startswith(prefix)
    return True


def _normalize_assets(raw_assets: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_assets, list):
        return []
    assets: list[dict[str, Any]] = []
    for entry in raw_assets:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        url = str(entry.get("browser_download_url") or "").strip()
        if not name or not _is_official_asset_url(url):
            continue
        digest_raw = str(entry.get("digest") or "").strip()
        sha256 = ""
        if digest_raw.lower().startswith("sha256:"):
            candidate = digest_raw.split(":", 1)[1].strip().lower()
            if len(candidate) == 64 and all(c in "0123456789abcdef" for c in candidate):
                sha256 = candidate
        try:
            size = max(0, int(entry.get("size") or 0))
        except (TypeError, ValueError):
            size = 0
        assets.append({"name": name, "url": url, "size": size, "sha256": sha256})
    return assets


def _select_latest_release(releases: list[dict[str, Any]], *, include_prerelease: bool) -> Optional[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for item in releases:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        tag = str(item.get("tag_name") or "").strip()
        if not tag:
            continue
        is_pre = bool(item.get("prerelease")) or is_prerelease_version(tag)
        if is_pre and not include_prerelease:
            continue
        candidates.append({
            "tag": tag,
            "version": tag.lstrip("vV"),
            "name": str(item.get("name") or tag).strip(),
            "prerelease": is_pre,
            "publishedAt": str(item.get("published_at") or ""),
            "notes": str(item.get("body") or "").strip()[:4000],
            "htmlUrl": str(item.get("html_url") or GITHUB_RELEASES_URL)
            if _is_official_release_url(str(item.get("html_url") or ""))
            else GITHUB_RELEASES_URL,
            "assets": _normalize_assets(item.get("assets")),
        })
    if not candidates:
        return None
    best = candidates[0]
    for cand in candidates[1:]:
        if is_newer_version(cand["version"], best["version"]):
            best = cand
    return best


def _resolve_update_plan(latest: Optional[dict[str, Any]], *, mode: str) -> tuple[Optional[dict[str, Any]], str]:
    if mode not in ("installed", "portable"):
        return None, "当前为源码运行模式，请通过 git pull 或前往官方 Releases 手动更新。"
    if not latest:
        return None, ""
    ver = latest["version"]
    expected_name = (
        f"LectureDesk-{ver}-windows-x64-setup.exe"
        if mode == "installed"
        else f"LectureDesk-{ver}-windows-x64-portable.zip"
    )
    assets = {a["name"]: a for a in (latest.get("assets") or [])}
    asset = assets.get(expected_name)
    checksum = assets.get("SHA256SUMS.txt")
    if not asset or not checksum:
        return None, "该版本缺少官方 Windows 安装包或 SHA256SUMS.txt 校验文件，请前往官方 Releases 手动查看。"
    hint = (
        "将下载官方安装版并严格校验 SHA-256；确认安装后会自动静默覆盖升级（保留原有笔记、模型与密钥）并重启。"
        if mode == "installed"
        else "将下载官方便携版并严格校验 SHA-256；确认更新后会自动替换程序文件（保留 data\\ 数据目录）并重启。"
    )
    return {"asset": asset, "checksum": checksum}, hint


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse SHA256SUMS.txt into {filename: lowercase_hex_digest}."""
    mapping: dict[str, str] = {}
    for line in str(text or "").splitlines():
        clean = line.strip()
        if not clean:
            continue
        match = _SHA_LINE_RE.fullmatch(clean)
        if not match:
            continue
        digest, raw_name = match.group(1).lower(), match.group(2).strip()
        file_name = Path(raw_name.replace("\\", "/")).name
        if file_name:
            mapping[file_name] = digest
    return mapping


def _stream_download_official(
    url: str,
    dest: Path,
    *,
    max_bytes: int = MAX_UPDATE_BYTES,
    timeout: float = 30.0,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> str:
    """Download from official GitHub release URLs, validating every redirect hop, and return SHA-256."""
    current_url = str(url or "").strip()
    if not _is_official_asset_url(current_url):
        raise Problem("拒绝从非官方白名单地址下载更新文件")

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    digest = hashlib.sha256()

    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            for _hop in range(7):
                if cancel_event and cancel_event.is_set():
                    raise Problem("更新下载已取消")
                if not _is_official_asset_url(current_url):
                    raise Problem("更新重定向指向非官方域名，已中止下载")
                with client.stream(
                    "GET",
                    current_url,
                    headers={"User-Agent": f"LectureDesk/{APP_VERSION}"},
                ) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location") or ""
                        next_url = urljoin(current_url, loc)
                        if not _is_official_asset_url(next_url):
                            raise Problem("更新重定向指向非官方域名，已中止下载")
                        current_url = next_url
                        continue
                    if not resp.is_success:
                        raise Problem(f"下载更新文件失败（HTTP {resp.status_code}）")
                    try:
                        total = max(0, int(resp.headers.get("Content-Length") or 0))
                    except (TypeError, ValueError):
                        total = 0
                    if total > max_bytes:
                        raise Problem("更新文件大小超出安全限制，已中止下载")
                    done = 0
                    with part.open("wb") as out:
                        for chunk in resp.iter_bytes(65536):
                            if cancel_event and cancel_event.is_set():
                                raise Problem("更新下载已取消")
                            if not chunk:
                                continue
                            done += len(chunk)
                            if done > max_bytes:
                                raise Problem("更新文件大小超出安全限制，已中止下载")
                            digest.update(chunk)
                            out.write(chunk)
                            if on_progress:
                                on_progress(done, max(total, done))
                        out.flush()
                        os.fsync(out.fileno())
                    part.replace(dest)
                    return digest.hexdigest()
            raise Problem("更新下载重定向次数过多，请前往官方 Releases 手动下载")
    except Problem:
        part.unlink(missing_ok=True)
        raise
    except (httpx.HTTPError, OSError) as exc:
        part.unlink(missing_ok=True)
        raise Problem("下载更新失败，请检查网络连接后重试或前往官方 Releases 手动下载") from exc


def _extract_portable_zip(zip_path: Path, staged_dir: Path) -> Path:
    """Validate and extract portable update ZIP into staged_dir safely."""
    if staged_dir.exists():
        shutil.rmtree(staged_dir, ignore_errors=True)
    staged_dir.mkdir(parents=True, exist_ok=True)
    total_uncompressed = 0
    has_exe = False

    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = archive.infolist()
            for info in infos:
                name = info.filename
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise Problem("更新压缩包包含不安全的符号链接，已拒绝应用")
                if "\\" in name or ":" in name or name.startswith("/"):
                    raise Problem("更新压缩包路径格式异常，已拒绝应用")
                if info.is_dir():
                    continue
                parts = PurePosixPath(name).parts
                if not parts or parts[0] != "LectureDesk" or len(parts) < 2:
                    raise Problem("更新压缩包结构与官方便携版不符，已拒绝应用")
                rel_parts = parts[1:]
                if any(part in ("", ".", "..") for part in rel_parts):
                    raise Problem("更新压缩包包含非法相对路径，已拒绝应用")
                total_uncompressed += max(0, int(info.file_size or 0))
                if total_uncompressed > MAX_UPDATE_BYTES:
                    raise Problem("更新压缩包解压体积异常，已拒绝应用")
                rel = Path(*rel_parts)
                target = (staged_dir / rel).resolve()
                if staged_dir.resolve() not in target.parents:
                    raise Problem("更新压缩包目标路径越界，已拒绝应用")
                if rel_parts == ("LectureDesk.exe",):
                    has_exe = True
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, 65536)
    except zipfile.BadZipFile as exc:
        shutil.rmtree(staged_dir, ignore_errors=True)
        raise Problem("下载的便携版压缩包损坏，请重新检查并下载") from exc
    except Problem:
        shutil.rmtree(staged_dir, ignore_errors=True)
        raise

    if not has_exe or not (staged_dir / "LectureDesk.exe").is_file():
        shutil.rmtree(staged_dir, ignore_errors=True)
        raise Problem("更新压缩包缺少 LectureDesk.exe，已拒绝应用")
    return staged_dir


def _launch_windows_ps1(ps1_path: Path, args: list[str]) -> None:
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(ps1_path),
        *args,
    ]
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )


def check_for_updates(
    *,
    current_version: str = APP_VERSION,
    include_prerelease: bool = False,
    timeout: float = 6.0,
    fetcher: Optional[Callable[[str, float], list[dict[str, Any]]]] = None,
    mode: Optional[str] = None,
) -> dict[str, Any]:
    """Check GitHub Releases for a newer version without affecting offline usability."""
    active_mode = mode or runtime_mode()
    try:
        if fetcher is not None:
            raw_releases = fetcher(GITHUB_RELEASES_API, timeout)
        else:
            with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                resp = client.get(
                    GITHUB_RELEASES_API,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": f"LectureDesk/{current_version}",
                    },
                )
            if resp.status_code == 404:
                raw_releases = []
            elif resp.status_code == 403:
                return {
                    "ok": False,
                    "offline": False,
                    "currentVersion": current_version,
                    "currentIsPrerelease": is_prerelease_version(current_version),
                    "runtimeMode": active_mode,
                    "hasUpdate": False,
                    "canSelfUpdate": False,
                    "latest": None,
                    "releasesUrl": GITHUB_RELEASES_URL,
                    "message": "GitHub API 访问频率暂时受限，可直接前往官方 Releases 页面查看最新版本。",
                }
            elif not resp.is_success:
                return {
                    "ok": False,
                    "offline": False,
                    "currentVersion": current_version,
                    "currentIsPrerelease": is_prerelease_version(current_version),
                    "runtimeMode": active_mode,
                    "hasUpdate": False,
                    "canSelfUpdate": False,
                    "latest": None,
                    "releasesUrl": GITHUB_RELEASES_URL,
                    "message": f"检查更新失败（HTTP {resp.status_code}），不影响本机离线使用。",
                }
            else:
                payload = resp.json()
                raw_releases = payload if isinstance(payload, list) else []
    except (httpx.HTTPError, OSError, ValueError):
        return {
            "ok": False,
            "offline": True,
            "currentVersion": current_version,
            "currentIsPrerelease": is_prerelease_version(current_version),
            "runtimeMode": active_mode,
            "hasUpdate": False,
            "canSelfUpdate": False,
            "latest": None,
            "releasesUrl": GITHUB_RELEASES_URL,
            "message": "当前处于离线状态或无法连接 GitHub，已自动跳过更新检查（离线功能不受影响）。",
        }

    latest = _select_latest_release(raw_releases, include_prerelease=include_prerelease)
    if latest is None:
        return {
            "ok": True,
            "offline": False,
            "currentVersion": current_version,
            "currentIsPrerelease": is_prerelease_version(current_version),
            "runtimeMode": active_mode,
            "hasUpdate": False,
            "canSelfUpdate": False,
            "latest": None,
            "releasesUrl": GITHUB_RELEASES_URL,
            "message": "当前暂无符合筛选条件的公开版本（可勾选「包含预发布版」查看测试版本）。",
        }

    has_update = is_newer_version(latest["version"], current_version)
    plan, self_hint = _resolve_update_plan(latest, mode=active_mode) if has_update else (None, "")
    return {
        "ok": True,
        "offline": False,
        "currentVersion": current_version,
        "currentIsPrerelease": is_prerelease_version(current_version),
        "runtimeMode": active_mode,
        "hasUpdate": has_update,
        "canSelfUpdate": bool(has_update and plan is not None),
        "updateAsset": plan["asset"] if plan else None,
        "checksumAsset": plan["checksum"] if plan else None,
        "selfUpdateHint": self_hint,
        "latest": latest,
        "releasesUrl": latest["htmlUrl"],
        "message": (
            f"发现新版本 {latest['tag']}（{'预发布版' if latest['prerelease'] else '稳定版'}），可直接一键校验更新或前往官方 Releases 下载。"
            if has_update
            else f"当前版本 v{current_version} 已是最新。"
        ),
    }


class UpdateManager:
    """Coordinate verified in-app download, SHA-256 verification, and safe Windows upgrade."""

    def __init__(
        self,
        updates_dir: Path,
        *,
        current_version: str = APP_VERSION,
        mode_fn: Callable[[], str] = runtime_mode,
        app_dir_fn: Callable[[], Path] = app_dir,
    ):
        self.updates_dir = Path(updates_dir)
        self.current_version = current_version
        self.mode_fn = mode_fn
        self.app_dir_fn = app_dir_fn
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._state: dict[str, Any] = {
            "stage": "idle",
            "version": "",
            "tag": "",
            "mode": "",
            "assetName": "",
            "bytesDone": 0,
            "bytesTotal": 0,
            "progress": 0.0,
            "sha256": "",
            "canApply": False,
            "message": "",
            "error": "",
            "stagedPath": "",
            "workDir": "",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                k: v for k, v in self._state.items()
                if k not in ("stagedPath", "workDir")
            }

    def cancel(self) -> dict[str, Any]:
        self._cancel.set()
        with self._lock:
            if self._state["stage"] in ("checking", "downloading", "verifying"):
                self._state.update({
                    "stage": "cancelled",
                    "canApply": False,
                    "message": "已取消本次更新下载",
                    "error": "",
                })
        return self.status()

    def start_download(
        self,
        *,
        include_prerelease: bool = False,
        checker: Optional[Callable[..., dict[str, Any]]] = None,
        downloader: Optional[Callable[..., str]] = None,
    ) -> dict[str, Any]:
        mode = self.mode_fn()
        if mode not in ("installed", "portable"):
            raise Problem("当前为源码运行模式，不支持安装包自动更新，请使用 git pull 或前往 Releases 手动更新。")

        with self._lock:
            if self._worker and self._worker.is_alive() and self._state["stage"] in ("checking", "downloading", "verifying"):
                raise Problem("已有正在进行的更新下载任务，请稍候或先取消")
            self._cancel.clear()
            self._state.update({
                "stage": "checking",
                "version": "",
                "tag": "",
                "mode": mode,
                "assetName": "",
                "bytesDone": 0,
                "bytesTotal": 0,
                "progress": 0.0,
                "sha256": "",
                "canApply": False,
                "message": "正在向 GitHub Releases 核对最新版本与校验清单…",
                "error": "",
                "stagedPath": "",
                "workDir": "",
            })

        check_fn = checker or check_for_updates
        dl_fn = downloader or _stream_download_official

        def _worker() -> None:
            work_dir: Optional[Path] = None
            try:
                info = check_fn(
                    current_version=self.current_version,
                    include_prerelease=include_prerelease,
                    mode=mode,
                )
                if not info.get("ok"):
                    raise Problem(info.get("message") or "检查更新失败")
                if not info.get("hasUpdate"):
                    with self._lock:
                        self._state.update({
                            "stage": "idle",
                            "canApply": False,
                            "message": info.get("message") or f"当前版本 v{self.current_version} 已是最新。",
                            "error": "",
                        })
                    return
                if not info.get("canSelfUpdate") or not info.get("updateAsset") or not info.get("checksumAsset"):
                    raise Problem(info.get("selfUpdateHint") or "该版本暂不支持应用内自动更新，请前往 Releases 手动下载。")

                latest = info["latest"]
                asset = info["updateAsset"]
                checksum_asset = info["checksumAsset"]
                version = str(latest["version"])
                work_dir = (self.updates_dir / version).resolve()
                work_dir.mkdir(parents=True, exist_ok=True)
                sums_path = work_dir / "SHA256SUMS.txt"
                asset_path = work_dir / asset["name"]

                with self._lock:
                    self._state.update({
                        "stage": "downloading",
                        "version": version,
                        "tag": str(latest["tag"]),
                        "assetName": asset["name"],
                        "bytesTotal": int(asset.get("size") or 0),
                        "message": f"正在下载 SHA256SUMS.txt 与 {asset['name']}…",
                    })

                dl_fn(
                    checksum_asset["url"],
                    sums_path,
                    max_bytes=MAX_CHECKSUM_BYTES,
                    cancel_event=self._cancel,
                )
                checksums = parse_sha256sums(sums_path.read_text(encoding="utf-8", errors="replace"))
                expected_sha = checksums.get(asset["name"])
                if not expected_sha:
                    raise Problem(f"官方 SHA256SUMS.txt 未包含 {asset['name']} 的校验值，已拒绝安装")
                if asset.get("sha256") and asset["sha256"] != expected_sha:
                    raise Problem("GitHub 元数据哈希与 SHA256SUMS.txt 不一致，已拒绝安装")

                def _on_progress(done: int, total: int) -> None:
                    pct = round(min(95.0, done / max(total, 1) * 95.0), 1)
                    with self._lock:
                        self._state.update({
                            "bytesDone": done,
                            "bytesTotal": total,
                            "progress": pct,
                            "message": f"正在下载 {asset['name']}（{done / 1e6:.1f} / {max(total, done) / 1e6:.1f} MB）…",
                        })

                actual_sha = dl_fn(
                    asset["url"],
                    asset_path,
                    max_bytes=MAX_UPDATE_BYTES,
                    cancel_event=self._cancel,
                    on_progress=_on_progress,
                ).lower()

                with self._lock:
                    self._state.update({
                        "stage": "verifying",
                        "progress": 97.0,
                        "message": "下载完成，正在核对 SHA-256 完整性…",
                    })

                if actual_sha != expected_sha:
                    asset_path.unlink(missing_ok=True)
                    raise Problem("更新包 SHA-256 校验失败，已自动删除不匹配文件，请改用官方 Releases 手动下载。")

                staged_target: Path
                if mode == "portable":
                    staged_target = _extract_portable_zip(asset_path, work_dir / "staged")
                else:
                    staged_target = asset_path

                with self._lock:
                    self._state.update({
                        "stage": "verified",
                        "bytesDone": asset_path.stat().st_size,
                        "bytesTotal": asset_path.stat().st_size,
                        "progress": 100.0,
                        "sha256": actual_sha,
                        "canApply": True,
                        "stagedPath": str(staged_target),
                        "workDir": str(work_dir),
                        "message": f"{asset['name']} SHA-256 校验通过，准备应用更新。",
                        "error": "",
                    })
            except Problem as exc:
                cancelled = self._cancel.is_set()
                with self._lock:
                    self._state.update({
                        "stage": "cancelled" if cancelled else "failed",
                        "canApply": False,
                        "stagedPath": "",
                        "error": "" if cancelled else str(exc),
                        "message": "已取消本次更新" if cancelled else str(exc),
                    })
            except Exception as exc:
                with self._lock:
                    self._state.update({
                        "stage": "failed",
                        "canApply": False,
                        "stagedPath": "",
                        "error": f"更新准备失败：{exc}",
                        "message": f"更新准备失败：{exc}",
                    })

        self._worker = threading.Thread(target=_worker, name="lecture-updater", daemon=True)
        self._worker.start()
        return self.status()

    def prepare_and_launch_apply(
        self,
        *,
        is_busy_fn: Optional[Callable[[], bool]] = None,
        pid: Optional[int] = None,
        launcher: Optional[Callable[[Path, list[str]], None]] = None,
        shutdown_fn: Optional[Callable[[], None]] = None,
    ) -> dict[str, Any]:
        """Spawn detached Windows updater script for verified payload and schedule clean shutdown."""
        if is_busy_fn and is_busy_fn():
            raise Problem("当前有正在进行的录制、离线解析或笔记生成任务，请等待完成后再更新。")

        with self._lock:
            if self._state["stage"] != "verified" or not self._state["canApply"]:
                raise Problem("请先完成更新包下载与 SHA-256 校验")
            mode = str(self._state["mode"])
            staged_path = Path(self._state["stagedPath"])
            work_dir = Path(self._state["workDir"])
            version = str(self._state["version"])
            tag = str(self._state["tag"])

        if mode not in ("installed", "portable"):
            raise Problem("当前运行模式不支持自动应用更新")
        if mode == "installed" and not staged_path.is_file():
            raise Problem("找不到已校验的安装包文件，请重新下载更新")
        if mode == "portable" and not (staged_path / "LectureDesk.exe").is_file():
            raise Problem("找不到已校验的便携版更新目录，请重新下载更新")

        if launcher is None and sys.platform != "win32":
            raise Problem("自动安装重启仅支持 Windows 客户端")

        target_app_dir = Path(self.app_dir_fn()).resolve()
        target_exe = target_app_dir / "LectureDesk.exe"
        ps1_path = work_dir / "apply_update.ps1"
        ps1_path.write_text(_APPLY_PS1, encoding="utf-8")

        args = [
            str(os.getpid() if pid is None else int(pid)),
            mode,
            str(staged_path),
            str(target_app_dir),
            str(target_exe),
            str(work_dir),
        ]
        (launcher or _launch_windows_ps1)(ps1_path, args)

        with self._lock:
            self._state.update({
                "stage": "applying",
                "canApply": False,
                "message": f"正在安装 {tag or version} 并重启应用，请稍候…",
            })

        if shutdown_fn is not None:
            timer = threading.Timer(0.6, shutdown_fn)
            timer.daemon = True
            timer.start()

        return {
            "applying": True,
            "restarting": True,
            "version": version,
            "tag": tag,
            "mode": mode,
            "message": f"SHA-256 校验通过，正在自动安装 {tag or version} 并重启新版（约 5–15 秒后可刷新使用）。",
        }
