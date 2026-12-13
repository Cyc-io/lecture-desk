"""Safe, offline-tolerant GitHub Releases update checker.

Design guarantees:
  - Read-only HTTPS GET to official GitHub Releases API (never downloads or runs remote installers).
  - Never blocks offline startup; short timeout and graceful Chinese error degradation.
  - Explicitly distinguishes stable releases from pre-releases.
  - Always directs users to the official GitHub Releases page for manual verified download.
"""
from __future__ import annotations

from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import httpx

from .version import (
    APP_VERSION,
    GITHUB_RELEASES_API,
    GITHUB_RELEASES_URL,
    is_newer_version,
    is_prerelease_version,
)


def _is_official_release_url(url: str) -> bool:
    try:
        parsed = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "github.com"
        and parsed.path.lower().startswith("/cyc-io/lecture-desk/releases")
    )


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
        })
    if not candidates:
        return None
    # Pick highest SemVer among eligible releases
    best = candidates[0]
    for cand in candidates[1:]:
        if is_newer_version(cand["version"], best["version"]):
            best = cand
    return best


def check_for_updates(
    *,
    current_version: str = APP_VERSION,
    include_prerelease: bool = False,
    timeout: float = 6.0,
    fetcher: Optional[Callable[[str, float], list[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Check GitHub Releases for a newer version without affecting offline usability."""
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
                    "hasUpdate": False,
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
                    "hasUpdate": False,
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
            "hasUpdate": False,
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
            "hasUpdate": False,
            "latest": None,
            "releasesUrl": GITHUB_RELEASES_URL,
            "message": "当前暂无符合筛选条件的公开版本（可勾选「包含预发布版」查看测试版本）。",
        }

    has_update = is_newer_version(latest["version"], current_version)
    return {
        "ok": True,
        "offline": False,
        "currentVersion": current_version,
        "currentIsPrerelease": is_prerelease_version(current_version),
        "hasUpdate": has_update,
        "latest": latest,
        "releasesUrl": latest["htmlUrl"],
        "message": (
            f"发现新版本 {latest['tag']}（{'预发布版' if latest['prerelease'] else '稳定版'}），请前往官方 GitHub Release 下载更新。"
            if has_update
            else f"当前版本 v{current_version} 已是最新。"
        ),
    }
