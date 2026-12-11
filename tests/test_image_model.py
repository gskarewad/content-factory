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


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_story_images.py"


class ImageModelTest(unittest.TestCase):
    def run_image_stage(self, config, extra_args=()):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "config").mkdir()
            image_dir = root / "data" / "images" / "test-video"
            image_dir.mkdir(parents=True)
            shutil.copyfile(SCRIPT, root / "scripts" / SCRIPT.name)
            (root / "config" / "settings.json").write_text(json.dumps(config))
            (root / "story.txt").write_text("story")
            (image_dir / "visual_prompt.txt").write_text("prompt")
            (image_dir / "story_metadata.json").write_text('{"marathi_title": "title"}')

            def save_image(path):
                Path(path).write_bytes(b"image")

            part = MagicMock()
            part.inline_data = b"image"
            part.as_image.return_value.save.side_effect = save_image
            client = MagicMock()
            client.models.generate_content.return_value.parts = [part]
            genai = types.ModuleType("google.genai")
            genai.Client = MagicMock(return_value=client)
            genai.types = types.SimpleNamespace(
                GenerateContentConfig=MagicMock(), ImageConfig=MagicMock()
            )
            google = types.ModuleType("google")
            google.genai = genai
            dotenv = types.ModuleType("dotenv")
            dotenv.load_dotenv = MagicMock()
            modules = {"google": google, "google.genai": genai, "dotenv": dotenv}
            argv = [
                str(root / "scripts" / SCRIPT.name), "--source", str(root / "story.txt"),
                "--video-id", "test-video", "--orientation", "landscape", "--generate",
                *extra_args,
            ]
            with patch.dict(sys.modules, modules), patch.dict(
                os.environ, {"GEMINI_KEY_IMAGE": "test-key"}, clear=True
            ), patch.object(sys, "argv", argv):
                runpy.run_path(str(root / "scripts" / SCRIPT.name), run_name="__main__")

            metadata = json.loads((image_dir / "image-generation.json").read_text())
            return client.models.generate_content.call_args.kwargs["model"], metadata

    def test_configured_model_is_used(self):
        model, metadata = self.run_image_stage(
            {"images": {"gemini_model": "gemini-3.1-flash-lite-image"}}
        )
        self.assertEqual(model, "gemini-3.1-flash-lite-image")
        self.assertEqual(metadata["image_model"], model)

    def test_cli_override_takes_precedence(self):
        model, metadata = self.run_image_stage(
            {"images": {"gemini_model": "configured"}},
            ["--image-model", "override"],
        )
        self.assertEqual(model, "override")
        self.assertEqual(metadata["image_model"], model)

    def test_existing_config_keeps_previous_default(self):
        model, _ = self.run_image_stage({"images": {"model": "local-model"}})
        self.assertEqual(model, "nano-banana-pro-preview")


if __name__ == "__main__":
    unittest.main()
