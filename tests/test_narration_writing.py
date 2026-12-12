import json
import os
import runpy
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]


class NarrationWritingTest(unittest.TestCase):
    def test_changed_source_does_not_reuse_writing_progress(self):
        for script, stage in (
            ("translate.py", "translation"),
            ("refine_marathi.py", "refinement"),
        ):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "scripts").mkdir()
                (root / "config").mkdir()
                shutil.copyfile(ROOT / "scripts" / script, root / "scripts" / script)
                (root / "config" / "settings.json").write_text(json.dumps({
                    "models": {"translation": "translation-model", "refinement": "refinement-model"}
                }))
                source = root / "story.txt"
                source.write_text("पहिली गोष्ट", encoding="utf-8")
                client = MagicMock()
                client.models.generate_content.return_value.text = "नवी गोष्ट"
                genai = types.ModuleType("google.genai")
                genai.Client = MagicMock(return_value=client)
                google = types.ModuleType("google")
                google.genai = genai
                dotenv = types.ModuleType("dotenv")
                dotenv.load_dotenv = MagicMock()
                modules = {"google": google, "google.genai": genai, "dotenv": dotenv}
                output_dir = root / "sample"

                with patch.dict(sys.modules, modules), patch.dict(
                    os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True
                ), patch.object(sys, "argv", [script, str(source), "--output-dir", str(output_dir)]):
                    runpy.run_path(str(root / "scripts" / script), run_name="__main__")
                    expected = "story_marathi.txt" if stage == "translation" else "story_refined.txt"
                    self.assertTrue((output_dir / expected).is_file())
                    self.assertFalse((root / "data" / "translations").exists())
                    source.write_text("दुसरी गोष्ट", encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, "does not match"):
                        runpy.run_path(str(root / "scripts" / script), run_name="__main__")
                    self.assertEqual(client.models.generate_content.call_count, 1)


if __name__ == "__main__":
    unittest.main()
