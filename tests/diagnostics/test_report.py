import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from replay_companion.diagnostics.report import DiagnosticReportExporter


class DiagnosticReportTests(unittest.TestCase):
    def test_zip_contains_only_manifest_and_sanitized_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            logs = root / "logs"
            logs.mkdir()
            (logs / "app.jsonl").write_text(
                json.dumps({"level": "ERROR", "message": "Authorization: Bearer test-secret", "details": {
                    "cookie": "test-cookie", "transcript": "private lecture transcript",
                    "student_account": "student-00001", "task_id": "task-a"}}, ensure_ascii=False) + "\n"
                + "download https://host.test/file?X-Amz-Signature=signed-secret\n",
                encoding="utf-8")
            (logs / "unrelated.log").write_text("not an allowlisted log type", encoding="utf-8")
            (root / "config.json").write_text('{"apiKey":"config-secret"}', encoding="utf-8")
            (root / "recording.wav").write_bytes(b"private audio")
            (root / "model.onnx").write_bytes(b"private model")
            profile = root / "browser_profile"
            profile.mkdir()
            (profile / "Cookies").write_text("private cookie database", encoding="utf-8")
            destination = root / "diagnostics.zip"

            DiagnosticReportExporter().export(destination, app_version="0.5-test",
                environment={"os": "Windows", "local_path": r"C:\Users\alice\private", "apiKey": "report-secret"},
                dependencies={"httpx": "test-version"},
                diagnostics={"findings": [{"status": "PASS", "transcript": "private"}]}, log_dir=logs)

            with zipfile.ZipFile(destination) as archive:
                names = set(archive.namelist())
                self.assertEqual(names, {"report.json", "logs/1.jsonl"})
                all_bytes = b"\n".join(archive.read(name) for name in sorted(names))
                text = all_bytes.decode("utf-8")
                for secret in ("test-secret", "test-cookie", "private lecture transcript", "student-00001",
                               "signed-secret", "config-secret", "private audio", "private model",
                               "browser_profile", "report-secret", "C:\\Users\\alice"):
                    self.assertNotIn(secret, text)
                self.assertNotIn("config.json", names)
                manifest = json.loads(archive.read("report.json"))
                self.assertEqual(manifest["app_version"], "0.5-test")
                self.assertEqual(manifest["dependencies"]["httpx"], "test-version")

    def test_unconfigured_logs_are_not_discovered_from_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "secret.jsonl").write_text('{"apiKey":"should-not-be-included"}', encoding="utf-8")
            destination = root / "report.zip"
            DiagnosticReportExporter().export(destination, app_version="x", environment={})
            with zipfile.ZipFile(destination) as archive:
                self.assertEqual(archive.namelist(), ["report.json"])
                self.assertNotIn("should-not-be-included", archive.read("report.json").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
