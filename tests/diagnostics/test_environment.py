import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from replay_companion.diagnostics.environment import EnvironmentDoctor, ModelFile, dependency_error, require_dependency


class EnvironmentDoctorTests(unittest.TestCase):
    def test_frozen_mode_does_not_require_python_or_node(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = EnvironmentDoctor(project_root=root, data_dir=root / "data",
                cache_dir=root / "models", mode="frozen", include_hardware=False).run()
        self.assertFalse(result["python"]["required"])
        self.assertFalse(result["node_npm"]["required"])
        self.assertFalse(result["dependencies"]["required"])
        self.assertIn(result["overall"], ("PASS", "WARNING", "ERROR"))

    def test_model_file_integrity_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "model.onnx"
            data.write_bytes(b"model test bytes")
            model = ModelFile("model.onnx", data, hashlib.sha256(data.read_bytes()).hexdigest(), data.stat().st_size)
            report = EnvironmentDoctor(project_root=root, data_dir=root / "data",
                cache_dir=root / "models", model_files=[model], mode="frozen", include_hardware=False).run()
            checked = next(item for item in report["findings"] if "models" in str(item.get("details", {})))
            self.assertEqual(checked["status"], "PASS")

            data.write_bytes(b"corrupt")
            report = EnvironmentDoctor(project_root=root, data_dir=root / "data",
                cache_dir=root / "models", model_files=[model], mode="frozen", include_hardware=False).run()
            model_finding = next(item for item in report["findings"] if item["summary"] == "模型缓存完整性已检查。")
            self.assertEqual(model_finding["status"], "ERROR")

    def test_missing_dependency_message_is_chinese_and_actionable(self):
        with patch("replay_companion.diagnostics.environment.importlib.util.find_spec", return_value=None):
            with self.assertRaises(RuntimeError) as caught:
                require_dependency("example_missing_dependency", "示例依赖")
        self.assertIn("缺少关键依赖", str(caught.exception))
        self.assertIn("安装", str(caught.exception))
        self.assertIn("缺少关键依赖", dependency_error("sherpa_onnx", "sherpa-onnx"))

    def test_audio_backend_initialization_failure_is_reported_not_raised(self):
        def fail_initialization():
            raise RuntimeError("simulated audio backend error")

        fake_audio_module = SimpleNamespace(PyAudio=fail_initialization)
        with patch("replay_companion.diagnostics.environment.os.name", "nt"), \
                patch.dict(sys.modules, {"pyaudiowpatch": fake_audio_module}):
            result, findings = EnvironmentDoctor._audio()
        self.assertEqual(result["wasapi_loopback"], "unavailable")
        self.assertEqual(findings[0]["status"], "WARNING")


if __name__ == "__main__":
    unittest.main()
