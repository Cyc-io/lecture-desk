"""Release policy checks using synthetic ZIPs, without loading Windows DLLs."""
from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pack

sys.path.insert(0, str(pack.ROOT / "packaging"))
import audit_windows as gate
from build_media import CONFIGURE, DLLS, HERE, LIBRARIES, sha256


class WindowsComplianceTests(unittest.TestCase):
    def test_registered_native_texts_and_build_files(self):
        for key, digest in gate.INVENTORY.items():
            if key.startswith("THIRD_PARTY_LICENSES/native/") and not key.endswith(("/Python.txt", "/Tk.txt")):
                path = HERE / "licenses" / Path(key).name
                self.assertEqual(sha256(path), digest)
                self.assertIn(path.relative_to(pack.ROOT).as_posix(), pack.FILES)
        for name in DLLS:
            self.assertIn(f"_internal/{name}", gate.INVENTORY)
        for name in ("hooks/hook-av.py", "build_media.py", "audit_windows.py", "windows-inventory.json",
                     "windows-requirements.txt", "MEDIA_BUILD.md", "installed.marker"):
            self.assertIn(f"packaging/{name}", pack.FILES)

    def test_reject_private_files_and_unreviewed_dlls(self):
        for name in ("Data/lesson.txt", "_internal/config.json", ".env.test", "models/model.int8.onnx",
                     "assets/lesson.MP4", "_internal/av.libs/libx264-165.dll", "libx265.DLL", "plugin.DlL",
                     "_internal/cv2/opencv_videoio_ffmpeg4140_64.dll", "_internal/avcodec-62.dll.",
                     "../settings", "models:secret", "_internal/cv2/data/other.py", "settings/key.pem"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                gate.check_member(f"LectureDesk/{name}")

    def test_exact_runtime_contract(self):
        config = " ".join(CONFIGURE)
        for name, version in LIBRARIES.items():
            gate.check_probe(name, version, "LGPL version 2.1 or later", config)
        for extra in ("--enable-libx264", "--enable-libx265", "--enable-gpl", "--enable-version3", "--enable-nonfree"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                gate.check_probe("avutil", "60.26.103", "LGPL version 2.1 or later", f"{config} {extra}")
        for version, license_text in (("60.26.103", "GPL version 2 or later"), ("60.0.0", "LGPL version 2.1 or later")):
            with self.assertRaises(ValueError):
                gate.check_probe("avutil", version, license_text, config)

    def test_missing_source_and_changed_license_stop_before_loading(self):
        with tempfile.TemporaryDirectory() as temp:
            portable, source, report = gate.artifact_paths(Path(temp))
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("binaries.json", "{}")
            with self.assertRaisesRegex(ValueError, "corresponding-source"):
                gate.audit(portable, source, report)
            key = "THIRD_PARTY_LICENSES/native/LGPL-2.1.txt"
            with patch.object(gate, "verify_source", return_value={}), patch.object(
                    gate, "INVENTORY", {key: gate.INVENTORY[key]}):
                for content in (None, "truncated"):
                    with zipfile.ZipFile(portable, "w") as archive:
                        if content:
                            archive.writestr(f"LectureDesk/{key}", content)
                    with self.assertRaisesRegex(ValueError, "LGPL-2.1"):
                        gate.audit(portable, source, report)
            self.assertFalse(report.exists())
