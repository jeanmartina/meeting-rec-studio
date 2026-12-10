"""Lightweight smoke tests for MeetingRec Studio packaging and core modules."""

from __future__ import annotations

import importlib.util
import py_compile
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src" / "meeting_rec"
BIN_DIR = REPO_ROOT / "bin"

sys.path.insert(0, str(SRC_DIR))


class TestMeetingRecStudioRepo(unittest.TestCase):
    def test_all_python_files_compile(self) -> None:
        targets = [
            BIN_DIR / "meeting-rec",
            BIN_DIR / "meeting-rec-tray",
            BIN_DIR / "meeting-rec-ui",
            SRC_DIR / "config_utils.py",
            SRC_DIR / "transcribe_worker.py",
            SRC_DIR / "clipboard_helper.py",
            SRC_DIR / "studio_library.py",
        ]
        for path in targets:
            self.assertTrue(path.exists(), f"Missing {path}")
            py_compile.compile(str(path), doraise=True)

    def test_shell_scripts_syntax(self) -> None:
        for script in (REPO_ROOT / "install.sh", REPO_ROOT / "uninstall.sh"):
            res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"Syntax error in {script}: {res.stderr}")

    def test_config_defaults_and_library_scan(self) -> None:
        import config_utils as cu
        import studio_library as sl

        self.assertIn("copy_note_to_clipboard", cu.DEFAULT_CONFIG)
        self.assertEqual(cu.DEFAULT_CONFIG["format"], "mp3")
        self.assertTrue(cu.DEFAULT_CONFIG["keep_audio"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "2026-12-10_09-00-00_Demo.md").write_text(
                "# Transcrição — 2026-12-10_09-00-00_Demo\n\n"
                "- **Data:** 2026-12-10 09:00:00\n"
                "- **Duração:** 01:15\n"
                "- **Idioma(s) detectado(s):** Português (pt, 99%)\n\n"
                "---\n\n"
                "Olá mundo teste.\n",
                encoding="utf-8",
            )
            (root / "2026-12-10_09-00-00_Demo.txt").write_text("Olá mundo teste.\n", encoding="utf-8")
            (root / "2026-12-10_09-00-00_Demo.mp3").write_bytes(b"ID3test")

            items = sl.read_library(root)
            self.assertEqual(len(items), 1)
            item = items[0]
            self.assertEqual(item.stem, "2026-12-10_09-00-00_Demo")
            self.assertIsNotNone(item.audio)
            self.assertIsNotNone(item.markdown)
            self.assertIn("Olá mundo", item.markdown_content)
            self.assertTrue(item.transcribed)

    def test_no_hardcoded_home_paths_in_repo(self) -> None:
        for path in [
            *BIN_DIR.glob("*"),
            *SRC_DIR.glob("*.py"),
            *(REPO_ROOT / "packaging").glob("*"),
            REPO_ROOT / "install.sh",
            REPO_ROOT / "uninstall.sh",
        ]:
            if not path.is_file():
                continue
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("/home/jeanmartina", content, f"Hardcoded user path found in {path}")

    def test_transcribe_worker_imports_cleanly(self) -> None:
        spec = importlib.util.spec_from_file_location("transcribe_worker", SRC_DIR / "transcribe_worker.py")
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["transcribe_worker"] = mod
        spec.loader.exec_module(mod)
        self.assertEqual(mod._format_ts(75.0), "01:15")


if __name__ == "__main__":
    unittest.main()
