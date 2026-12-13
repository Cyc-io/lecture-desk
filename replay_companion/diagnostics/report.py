"""Explicit allowlist diagnostic ZIP export with privacy scrubbing."""

from __future__ import annotations

import json
import os
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from replay_companion.security.logging import sanitize_data, sanitize_text


class ReportExportError(RuntimeError):
    """A diagnostic archive could not be safely produced."""


class DiagnosticReportExporter:
    """Export only a fixed manifest and sanitized JSONL logs.

    No directory is recursively archived. Config files, browser profiles,
    recordings, slides, models, transcripts, and arbitrary attachments have no
    path into this allowlist.
    """

    MANIFEST_NAME = "report.json"
    LOG_PREFIX = "logs/"

    def __init__(self, *, max_log_file_bytes: int = 2 * 1024 * 1024,
                 max_total_log_bytes: int = 10 * 1024 * 1024) -> None:
        self.max_log_file_bytes = max_log_file_bytes
        self.max_total_log_bytes = max_total_log_bytes

    @staticmethod
    def _safe_log_line(line: str) -> str:
        try:
            value = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            return sanitize_text(line)
        sanitized = sanitize_data(value)
        return json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"))

    def _logs(self, log_dir: str | os.PathLike[str] | None) -> list[tuple[str, bytes]]:
        if log_dir is None:
            return []
        root = Path(log_dir).resolve()
        candidates = list(root.glob("*.jsonl"))

        selected: list[tuple[str, bytes]] = []
        total = 0
        for path in sorted(candidates, key=lambda item: item.name):
            try:
                if path.suffix.lower() != ".jsonl" or path.is_symlink() or not path.is_file():
                    continue
                resolved = path.resolve(strict=True)
                if resolved.parent != root:
                    continue
                size = resolved.stat().st_size
                if size > self.max_log_file_bytes or total + size > self.max_total_log_bytes:
                    continue
                raw = resolved.read_text("utf-8", errors="replace")
            except OSError:
                continue
            sanitized_lines = [self._safe_log_line(line) for line in raw.splitlines()]
            content = ("\n".join(sanitized_lines) + ("\n" if sanitized_lines else "")).encode("utf-8")
            if len(content) > self.max_log_file_bytes or total + len(content) > self.max_total_log_bytes:
                continue
            total += len(content)
            selected.append((f"{self.LOG_PREFIX}{len(selected) + 1}.jsonl", content))
        return selected

    def export(self, destination: str | os.PathLike[str], *, app_version: str,
               environment: dict[str, Any], dependencies: dict[str, Any] | None = None,
               diagnostics: dict[str, Any] | None = None,
               log_dir: str | os.PathLike[str] | None = None) -> Path:
        """Write a ZIP containing ``report.json`` and sanitized ``logs/*.jsonl``."""
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "app_version": sanitize_text(str(app_version)),
            "environment": sanitize_data(environment),
            "dependencies": sanitize_data(dependencies or {}),
            "diagnostics": sanitize_data(diagnostics or {}),
        }
        report_bytes = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        logs = self._logs(log_dir)
        temporary: Path | None = None
        try:
            descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
            os.close(descriptor)
            temporary = Path(name)
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(self.MANIFEST_NAME, report_bytes)
                for archive_name, content in logs:
                    archive.writestr(archive_name, content)
            with temporary.open("rb+") as stream:
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            temporary = None
            return target
        except (OSError, zipfile.BadZipFile) as exc:
            raise ReportExportError("生成脱敏诊断报告失败。") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
