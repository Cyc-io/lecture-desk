from __future__ import annotations

import subprocess
import re
import sys
import unittest

from replay_companion.__main__ import assets


class StartupAssetTests(unittest.TestCase):
    def test_dashboard_and_detail_controls(self):
        static = assets()
        html = static["/"][1].decode()
        script = static["/app.js"][1].decode()
        self.assertEqual(re.findall(r'data-view="(\w+)"', html), ["dashboard", "library", "tasks", "evaluation", "settings"])
        self.assertEqual(re.findall(r'data-entry="(\w+)"', html), ["cloud_offline", "local_mp4"])
        self.assertEqual(re.findall(r'data-course-mode="(\w+)"', html), ["read", "edit", "export"] * 2)
        for removed in ("dashMetrics", "dashLocalMp4Btn", "readerGoEditorBtn", "editorBackReaderBtn"):
            self.assertNotIn(removed, html + script)

    def test_server_import_defers_heavy_optional_dependencies(self):
        check = (
            "import sys; import replay_companion.__main__; "
            "print(','.join(sorted(set(sys.modules) & "
            "{'av','cv2','numpy','sherpa_onnx','docx','lxml','pypdf','PIL'})))"
        )
        result = subprocess.run(
            [sys.executable, "-c", check],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), "")

    def test_katex_fonts_are_lazy_static_assets(self):
        static = assets()
        css = static["/math.css"][1].decode("utf-8")
        font_assets = {path: value for path, value in static.items() if path.startswith("/math-fonts/")}
        self.assertTrue(font_assets)
        self.assertTrue(all(hasattr(value[1], "read_bytes") for value in font_assets.values()))
        self.assertNotIn("data:font/woff2;base64,", css)
        self.assertIn("/math-fonts/KaTeX_Main-Regular.woff2", css)


if __name__ == "__main__":
    unittest.main()
