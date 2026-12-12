import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_pipeline_offline
from generate_scene_images import image_signature
from offline_config import load_offline


class OfflineOrchestratorTest(unittest.TestCase):
    def test_stage_skips_only_matching_signature_and_existing_output(self):
        cfg = load_offline({})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output, job_path = root / "input", root / "output", root / "job.json"
            source.write_text("input")
            job = {"stages": {}}

            def run(command, stage, job, path):
                output.write_text("output")
                job["stages"][stage] = {"status": "completed"}

            with patch.object(run_pipeline_offline, "run_command", side_effect=run) as command:
                for value in (1, 1, 2):
                    run_pipeline_offline.run_stage(job, job_path, cfg, "test", [], [output], [source], {"value": value})
                self.assertEqual(command.call_count, 2)

    def test_missing_or_changed_image_sidecar_is_not_complete(self):
        cfg = load_offline({})["images"]
        scene = {"index": 0, "prompt": "A story"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scenes = root / "scenes.json"
            scenes.write_text(json.dumps({"scenes": [scene]}))
            image = root / "scenes" / "landscape" / "scene-0001.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"png")
            check = lambda: run_pipeline_offline._all_images_exist(scenes, root, ["landscape"], cfg)
            self.assertFalse(check())
            image.with_suffix(".json").write_text(json.dumps(image_signature(scene, "landscape", cfg)))
            self.assertTrue(check())
            scene["prompt"] = "Changed story"
            scenes.write_text(json.dumps({"scenes": [scene]}))
            self.assertFalse(check())

    def test_dry_run_does_not_launch_stages(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "run_pipeline_offline.py"
        result = subprocess.run([sys.executable, str(script), "https://example.com", "--dry-run"],
                                capture_output=True, text=True, check=True)
        self.assertIn("Gemini stages require internet", result.stdout)
        self.assertIn("scene_prompts", result.stdout)


if __name__ == "__main__":
    unittest.main()
