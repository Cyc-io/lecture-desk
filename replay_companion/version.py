"""Single source of truth for Lecture Desk version and release metadata."""
from __future__ import annotations

import re

APP_NAME = "Lecture Desk"
APP_VERSION = "1.0.0-rc.1"
APP_VERSION_TUPLE = (1, 0, 0, 1)
GITHUB_OWNER = "Cyc-io"
GITHUB_REPO = "lecture-desk"
GITHUB_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
GITHUB_RELEASES_URL = f"{GITHUB_URL}/releases"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

_SEMVER_RE = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


def parse_semver(version: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]:
    """Parse SemVer into a sortable key where final releases sort higher than pre-releases."""
    m = _SEMVER_RE.fullmatch(str(version or "").strip())
    if not m:
        raise ValueError(f"Invalid version: {version}")
    major, minor, patch = int(m.group("major")), int(m.group("minor")), int(m.group("patch"))
    pre_raw = m.group("pre")
    if not pre_raw:
        return (major, minor, patch, 1, ())
    parts: list[tuple[int, int | str]] = []
    for token in re.split(r"[.-]", pre_raw):
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            # Handle compact tokens like rc1 -> ("rc", 1)
            compact = re.fullmatch(r"([A-Za-z]+)(\d+)", token)
            if compact:
                parts.append((1, compact.group(1).lower()))
                parts.append((0, int(compact.group(2))))
            else:
                parts.append((1, token.lower()))
    return (major, minor, patch, 0, tuple(parts))


def is_prerelease_version(version: str) -> bool:
    try:
        return parse_semver(version)[3] == 0
    except ValueError:
        return "-" in str(version or "")


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    """Return True iff candidate SemVer is strictly newer than current."""
    try:
        return parse_semver(candidate) > parse_semver(current)
    except ValueError:
        return False
