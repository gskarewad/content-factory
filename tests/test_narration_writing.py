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
sys.path.insert(0, str(ROOT / "scripts"))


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


class RefinementRetryTest(unittest.TestCase):
    class ServerError(Exception):
        def __init__(self, code):
            self.code = code

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        (root / "scripts").mkdir()
        (root / "config").mkdir()
        script = root / "scripts" / "refine_marathi.py"
        shutil.copyfile(ROOT / "scripts" / script.name, script)
        (root / "config" / "settings.json").write_text(json.dumps({
            "models": {"refinement": "refinement-model"}
        }))
        self.client = MagicMock()
        genai = types.ModuleType("google.genai")
        genai.Client = MagicMock(return_value=self.client)
        genai.errors = types.SimpleNamespace(ServerError=self.ServerError)
        google = types.ModuleType("google")
        google.genai = genai
        dotenv = types.ModuleType("dotenv")
        dotenv.load_dotenv = MagicMock()
        with patch.dict(sys.modules, {"google": google, "google.genai": genai, "dotenv": dotenv}), \
             patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            self.refine_batch = runpy.run_path(str(script))["refine_batch"]

    @patch("time.sleep")
    def test_unavailable_model_retries_beyond_original_limit(self, sleep):
        self.client.models.generate_content.side_effect = [
            self.ServerError(503), self.ServerError(503), self.ServerError(503),
            types.SimpleNamespace(text="refined")
        ]
        self.assertEqual(self.refine_batch("text", 1, 1), "refined")
        self.assertEqual(self.client.models.generate_content.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [10, 20, 40])

    @patch("time.sleep")
    def test_persistent_unavailability_surfaces_error(self, sleep):
        self.client.models.generate_content.side_effect = self.ServerError(503)
        with self.assertRaises(self.ServerError):
            self.refine_batch("text", 1, 1)
        self.assertEqual(self.client.models.generate_content.call_count, 6)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [10, 20, 40, 60, 60])

    @patch("time.sleep")
    def test_other_server_errors_are_not_retried(self, sleep):
        self.client.models.generate_content.side_effect = self.ServerError(500)
        with self.assertRaises(self.ServerError):
            self.refine_batch("text", 1, 1)
        self.assertEqual(self.client.models.generate_content.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
